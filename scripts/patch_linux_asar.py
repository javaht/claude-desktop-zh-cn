#!/usr/bin/env python3
"""为 Linux 版 Claude Desktop 安装中文前端词表。

支持官方 deb 包与 claude-desktop-rpm（ajithakdev/claude-desktop-rpm，Fedora 等 RPM 发行版）共用的两种布局：

* Claude 4.29+：前端打包在 ``resources/ion-dist.asar``，脚本先解包到临时目录，
  合并词表、注册语言白名单并汉化硬编码文案后重新打包（Linux 的 Electron 不校验 asar 完整性，
  也没有 Info.plist，因此不需要重签名）。
* 更早版本：``resources/ion-dist/`` 是普通目录，直接在临时副本上修改后输出。

Claude 5.x 桌面壳层从 ``app.asar`` 加载官方 zh-Hans / zh-Hant 词表。
壳层补丁保留官方译文，以仓库词表补齐缺失项。

用法:
    python3 patch_linux_asar.py --resources <resources 目录> --lang zh-CN \
        --output /path/to/ion-dist.asar
    python3 patch_linux_asar.py --resources <resources 目录> --check-patched
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import patch_claude_zh_cn as patcher  # noqa: E402

TARGET_CODES = {
    "zh-CN": "zh-Hans",
    "zh-TW": "zh-Hant",
    "zh-HK": "zh-Hant",
}
PATCHED_CODES = ("zh-Hans", "zh-Hant")
LEGACY_DESKTOP_HASH_KEY = "claudeDesktopZhOriginalSha256"
SHA256_RE = re.compile(r"[0-9a-f]{64}")


def log(message: str) -> None:
    print(message, flush=True)


def find_frontend_bundle(resources: Path) -> tuple[str, Path]:
    asar = resources / "ion-dist.asar"
    directory = resources / "ion-dist"
    if asar.is_file():
        return "asar", asar
    if directory.is_dir() and any(directory.rglob("*.js")):
        return "directory", directory
    raise SystemExit(
        f"未找到前端资源：{asar} 或包含 JS 的 {directory}。\n"
        "Claude Desktop 的目录结构可能已变化，请携带版本号反馈。"
    )


def is_patched(resources: Path) -> bool:
    mode, bundle = find_frontend_bundle(resources)
    if mode == "directory":
        return any((bundle / "i18n" / f"{code}.json").exists() for code in PATCHED_CODES)
    data = bundle.read_bytes()
    _size, _header_string, header = patcher.read_asar_header(data, bundle)
    paths = {relative for relative, _entry in patcher.walk_asar_entries(header)}
    return any(f"i18n/{code}.json" in paths for code in PATCHED_CODES)


def merge_js_only_messages(target_path: Path, overlay_path: Path) -> int:
    """Append message ids that exist only in the JS bundles, not in en-US."""
    if not overlay_path.exists():
        return 0
    target = patcher.load_json(target_path)
    overlay = patcher.load_json(overlay_path)
    if not isinstance(target, dict) or not isinstance(overlay, dict):
        raise SystemExit(f"词表格式不受支持: {target_path} / {overlay_path}")
    added = 0
    for key, value in overlay.items():
        if isinstance(value, str) and value.strip():
            target[key] = value
            added += 1
    patcher.save_json(target_path, target)
    return added


def merge_catalog(base_path: Path, overlay_path: Path, target_path: Path) -> tuple[int, int]:
    """Merge an overlay catalog into the current en-US catalog."""
    base = patcher.load_json(base_path)
    overlay = patcher.load_json(overlay_path) if overlay_path.exists() else {}
    if not isinstance(base, dict) or not isinstance(overlay, dict):
        raise SystemExit(f"词表格式不受支持: {base_path} / {overlay_path}")
    merged: dict[str, object] = {}
    translated = 0
    for key, value in base.items():
        if key in overlay:
            merged[key] = overlay[key]
            if overlay[key] != value:
                translated += 1
        else:
            merged[key] = value
    patcher.save_json(target_path, merged)
    return translated, len(base) - translated


def desktop_status(archive: Path, state: Path | None = None) -> tuple[str, str, str]:
    """Return the status, original SHA-256, and SHA-256 of the current archive."""
    data = archive.read_bytes()
    _, _, header = patcher.read_asar_header(data, archive)
    current = hashlib.sha256(data).hexdigest()
    if LEGACY_DESKTOP_HASH_KEY in header:
        original = header[LEGACY_DESKTOP_HASH_KEY]
        if not isinstance(original, str) or not SHA256_RE.fullmatch(original):
            raise SystemExit(f"旧版壳层补丁的原始文件摘要无效: {archive}")
        return "patched", original, current

    if state is not None:
        try:
            record = json.loads(state.read_bytes())
        except FileNotFoundError:
            return "clean", current, current
        except (OSError, ValueError) as exc:
            raise SystemExit(f"无法读取壳层补丁状态: {state}: {exc}") from exc
        original = record.get("original") if isinstance(record, dict) else None
        patched = record.get("patched") if isinstance(record, dict) else None
        if (not isinstance(original, str) or not SHA256_RE.fullmatch(original)
                or not isinstance(patched, list) or not 1 <= len(patched) <= 2
                or any(not isinstance(digest, str) or not SHA256_RE.fullmatch(digest)
                       or digest == original for digest in patched)):
            raise SystemExit(f"壳层补丁状态中的摘要无效: {state}")
        if current in patched:
            return "patched", original, current

    return "clean", current, current


def record_desktop_patch(archive: Path, output: Path, state: Path, expected: str) -> None:
    _, original, current = desktop_status(archive, state)
    if current != expected:
        raise SystemExit("安装期间 app.asar 已变化，请重新运行补丁。")
    new_hash = hashlib.sha256(output.read_bytes()).hexdigest()
    if new_hash == original:
        raise SystemExit("壳层补丁输出与原始 app.asar 相同。")
    # 替换归档之前同时识别当前补丁和新补丁，中断后可从任一侧继续。
    record = {"original": original, "patched": sorted({current, new_hash} - {original})}
    handle = tempfile.NamedTemporaryFile(mode="w", dir=state.parent, encoding="utf-8", delete=False)
    staged = Path(handle.name)
    try:
        with handle:
            json.dump(record, handle)
            handle.write("\n")
        os.replace(staged, state)
    finally:
        staged.unlink(missing_ok=True)


def patch_desktop(archive: Path, lang: str, output: Path) -> None:
    data = archive.read_bytes()
    header_size, _, header = patcher.read_asar_header(data, archive)
    if LEGACY_DESKTOP_HASH_KEY in header:
        raise SystemExit("生成壳层补丁需要原始 app.asar")

    locale = TARGET_CODES[lang]
    base_entry = "resources/i18n/en-US.json"
    locale_entry = f"resources/i18n/{locale}.json"
    base_content = patcher.read_asar_entry(data, header_size, header, base_entry)
    locale_content = patcher.read_asar_entry(data, header_size, header, locale_entry)
    if base_content is None or locale_content is None:
        log(f"当前版本没有可补全的官方 {locale} 壳层词表，跳过壳层补丁。")
        return

    base = json.loads(base_content)
    native = json.loads(locale_content)
    overlay = patcher.load_json(patcher.RESOURCES / f"desktop-{lang}.json")
    extra_path = patcher.RESOURCES / f"desktop-extra-{lang}.json"
    extra = patcher.load_json(extra_path) if extra_path.exists() else {}
    if not all(isinstance(catalog, dict) for catalog in (base, native, overlay, extra)):
        raise SystemExit(f"壳层词表格式不受支持: {archive}")
    additions = {
        key: value
        for key, value in overlay.items()
        if key in base and not native.get(key)
        and isinstance(value, str) and value.strip() and value != base[key]
    }
    # 独立窗口（如第三方推理配置）从前端 chunk 渲染，但文案取自壳层词表。
    # 这些条目在壳层 en-US 词表里没有对应键，直接按消息 id 注入当前语言词表。
    extras = {
        key: value
        for key, value in extra.items()
        if not native.get(key)
        and isinstance(value, str) and value.strip() and value != base.get(key)
    }
    if not additions and not extras:
        log(f"官方 {locale} 壳层词表没有可补全的条目。")
        return

    content = json.dumps(native | additions | extras, ensure_ascii=False, indent=2).encode("utf-8")
    payload_start = 8 + header_size
    entry = patcher.asar_entry(header, locale_entry)
    assert entry is not None
    # 追加新词表并重指向该条目，其他文件的载荷、偏移和外置/可执行标记原样保留。
    entry.update(size=len(content), offset=str(len(data) - payload_start),
                 integrity=patcher.asar_content_integrity(content))
    with output.open("wb") as destination:
        destination.write(patcher.encode_asar_header(header))
        destination.write(memoryview(data)[payload_start:])
        destination.write(content)
    log(f"已补全 {locale} 桌面壳层词表: {len(additions)} 条，注入独立窗口词条 {len(extras)} 条")


def install_overrides(work: Path, target_code: str, merged_frontend: dict) -> None:
    i18n = work / "i18n"
    template = i18n / "en-US.overrides.json"
    if not template.exists():
        candidates = sorted(i18n.glob("*.overrides.json"))
        if not candidates:
            return
        template = candidates[0]
    keys = patcher.load_json(template)
    out = {key: merged_frontend[key] for key in keys if key in merged_frontend}
    patcher.save_json(i18n / f"{target_code}.overrides.json", out)
    log(f"已写入前端 overrides {target_code}: {len(out)} 条")


def verify_work_dir(work: Path, target_code: str) -> int:
    catalog = work / "i18n" / f"{target_code}.json"
    if not catalog.is_file():
        raise SystemExit(f"词表未写入: {catalog}")
    dynamic = work / "i18n" / "dynamic" / f"{target_code}.json"
    if (work / "i18n" / "dynamic" / "en-US.json").exists() and not dynamic.is_file():
        raise SystemExit(f"dynamic 词表未写入: {dynamic}")

    hits = 0
    for js_path in work.rglob("*.js"):
        text = js_path.read_text(encoding="utf-8", errors="ignore")
        for match in patcher.LANG_LIST_RE.finditer(text):
            if f'"{target_code}"' in match.group(0):
                hits += 1
    if hits == 0:
        raise SystemExit(
            "补丁未生效：前端 bundle 中没有找到包含 "
            f'"{target_code}" 的语言白名单。Claude Desktop 可能改动了前端结构。'
        )
    return hits



_HAN_RE = re.compile(r"[\u3400-\u9fff]")
# \u53cd\u5411\u6620\u5c04\u8fd8\u8981\u8986\u76d6\u53ea\u7531\u4e2d\u6587\u6807\u70b9\u7ec4\u6210\u7684\u6587\u672c\u8282\u70b9\uff08\u201c\u3002\u201d\u201c\uff09\u201d\u7b49\uff09\uff0c\u5426\u5219\u82f1\u6587\u754c\u9762
# \u5728\u52a0\u7c97\uff0f\u5185\u8054\u4ee3\u7801\u8fb9\u754c\u5904\u4f1a\u6b8b\u7559\u5168\u89d2\u6807\u70b9\u3002
_ZH_TEXT_RE = re.compile(r"[\u3000-\u303f\u3400-\u9fff\uff01-\uffef]")
_ZH_PUNCT_TABLE = str.maketrans(
    {
        "\uff0c": ",", "\u3002": ".", "\uff1b": ";", "\uff1a": ":", "\u3001": ",", "\uff01": "!",
        "\uff1f": "?", "\uff08": "(", "\uff09": ")", "\u201c": '"', "\u201d": '"', "\u2018": "'",
        "\u2019": "'", "\u300a": "<", "\u300b": ">", "\u2014": "-", "\u2026": "...", "\u3000": " ",
    }
)
_REVERSE_SCRIPT = r"""
;(function(){
if(typeof document==="undefined"||!document.documentElement)return;
var g=globalThis;
if(g.__claudeZhReverseLocaleLayer)return;
g.__claudeZhReverseLocaleLayer=1;
var M=__CLAUDE_ZH_REVERSE_MAP__;
var MF=__CLAUDE_ZH_REVERSE_FRAGMENTS__;
var R=__CLAUDE_ZH_REVERSE_REGEX__.map(function(x){return [new RegExp(x[0]),x[1]]});
var A=["title","aria-label","placeholder","alt"];
var started=false,reloading=false,det=null,detAt=0;
function activeLocale(){
  try{var s=localStorage.getItem("spa:locale");if(s)return s}catch(e){}
  return document.documentElement.lang||""
}
// 壳层托管窗口的 localStorage/lang 可能滞后于实际界面语言，直接看界面：
// 只统计短文本节点（标签、按钮），长文档段落不参与，避免中文长文把英文
// 界面误判成中文。样本不足或比例接近时返回 null，回落到 locale 信号。
function looksEnglish(){
  var now=Date.now();
  // 缓存要长于 2 秒轮询，否则每个 tick 都会重扫整页；语言信号变化时清空缓存。
  if(detAt&&now-detAt<5000)return det;
  detAt=now;
  try{
    var w=document.createTreeWalker(document.body||document.documentElement,NodeFilter.SHOW_TEXT,null,false),n,han=0,lat=0,k=0;
    while((n=w.nextNode())&&k<3000){
      var p=n.parentElement;
      if(!p||skip(p))continue;
      var s=n.nodeValue.trim();
      if(!s||s.length>25||s.indexOf("\n")>=0)continue;
      k++;
      if(/[㐀-鿿]/.test(s))han++;
      else if(/[A-Za-z]{3}/.test(s))lat++;
    }
    if(han+lat<8)return det=null;
    if(lat>=han*1.5)return det=true;
    if(han>=lat*1.5)return det=false;
    return det=null;
  }catch(e){return det=null}
}
function isZh(){
  // spa:locale 是权威信号：界面里的英文聊天、代码或文档再多，也不能据此
  // 把中文界面判成英文。只有拿不到 spa:locale 时才看界面采样和 lang。
  try{var s=localStorage.getItem("spa:locale");if(s)return /^zh/i.test(s)}catch(e){}
  var en=looksEnglish();
  if(en!==null)return !en;
  return /^zh/i.test(document.documentElement.lang||"")
}
function skip(el){
  if(!el)return false;
  if(el.isContentEditable)return true;
  if(!el.closest)return false;
  return !!el.closest('textarea,input,script,style,noscript,[data-testid*="message"],[data-testid*="conversation"],[data-testid="sidebar-recents"],[data-testid="sidebar-projects"],[data-testid="session-title-split"],[data-testid="chat-title-split"],[data-testid="name-session"],[data-testid="name-chat"]');
}
// 长文档拆出的短片段只在这些富文本节点里还原：设置页“详细信息”、Markdown
// 段落和其加粗／链接／代码锚点。标题（h1-h6）不在此列，避免改到用户标题。
function fragmentContext(el){
  if(!el||!el.closest)return false;
  return !!el.closest('p,li,dd,dt,blockquote,td,th,strong,em,a,code,pre');
}
function skipAttr(el){
  if(!el)return true;
  if(el.isContentEditable)return true;
  if(!el.closest)return false;
  return !!el.closest('script,style,noscript');
}
function one(n){
  if(!n||!n.nodeValue)return;
  var s=n.nodeValue,t=s.trim();
  if(!t)return;
  var e=M[t];
  if(e!==undefined&&e!==t){
    var i=s.indexOf(t);
    if(i>=0){n.nodeValue=s.slice(0,i)+e+s.slice(i+t.length);return}
  }
  var f=MF[t];
  if(f!==undefined&&f!==t&&fragmentContext(n.parentElement)){
    var j=s.indexOf(t);
    if(j>=0){n.nodeValue=s.slice(0,j)+f+s.slice(j+t.length);return}
  }
  for(var r=0;r<R.length;r++){
    if(!R[r][0].test(t))continue;
    var v=t.replace(R[r][0],R[r][1]);
    if(v===t)continue;
    var k=s.indexOf(t);
    if(k>=0)n.nodeValue=s.slice(0,k)+v+s.slice(k+t.length);
    return;
  }
}
function walk(root){
  if(!started||isZh()||!root)return;
  if(root.nodeType===3){one(root);return}
  if(root.nodeType!==1||skip(root))return;
  var w=document.createTreeWalker(root,NodeFilter.SHOW_TEXT,null,false),n;
  while((n=w.nextNode())){if(!skip(n.parentElement))one(n)}
  var es=root.querySelectorAll("*");
  for(var i=0;i<es.length;i++){
    var el=es[i];if(skipAttr(el))continue;
    for(var j=0;j<A.length;j++){
      var v=el.getAttribute(A[j]);if(!v)continue;
      var t=v.trim(),e=M[t];
      if(e===undefined)continue;
      var k=v.indexOf(t);
      el.setAttribute(A[j],v.slice(0,k)+e+v.slice(k+t.length));
    }
  }
}
function start(){
  if(started||isZh())return;
  started=true;
  walk(document.body||document.documentElement);
}
function onLang(){
  // 只有明确切到中文才整页重载；界面采样只决定是否启动还原，不能触发刷新。
  if(/^zh/i.test(activeLocale())){
    if(started&&!reloading){reloading=true;location.reload()}
    return;
  }
  if(!isZh())start();
}
function resetDetection(){det=null;detAt=0}
new MutationObserver(function(){resetDetection();onLang()}).observe(document.documentElement,{attributes:true,attributeFilter:["lang"]});
window.addEventListener("storage",function(e){if(!e.key||e.key==="spa:locale"){resetDetection();onLang()}});
setInterval(onLang,2000);
new MutationObserver(function(ms){
  if(!started||isZh())return;
  for(var i=0;i<ms.length;i++){
    var m=ms[i];
    if(m.type==="characterData"){if(!skip(m.target.parentElement))one(m.target)}
    else{for(var j=0;j<m.addedNodes.length;j++){var n=m.addedNodes[j];if(n.nodeType===1||n.nodeType===3)walk(n)}}
  }
}).observe(document.documentElement,{subtree:true,childList:true,characterData:true});
new MutationObserver(function(ms){
  if(!started||isZh())return;
  for(var i=0;i<ms.length;i++){
    var el=ms[i].target;if(!el||el.nodeType!==1||skipAttr(el))continue;
    for(var j=0;j<A.length;j++){
      var v=el.getAttribute(A[j]),t=v&&v.trim(),e=t&&M[t];
      if(e===undefined)continue;
      var k=v.indexOf(t);
      el.setAttribute(A[j],v.slice(0,k)+e+v.slice(k+t.length));
    }
  }
}).observe(document.documentElement,{subtree:true,attributes:true,attributeFilter:A});
var api=g["claude.hybrid"]&&g["claude.hybrid"].DesktopIntl;
function fallback(){setTimeout(function(){if(!isZh())start()},2500)}
if(api&&api.getInitialLocale){
  try{api.getInitialLocale().then(function(r){
    var l=r&&(r.locale||r.language);
    if(l&&!/^zh/i.test(String(l)))start();
    else if(!l)fallback();
  },fallback)}catch(e){fallback()}
}else fallback();
})();
"""


def _decode_js_text(value: str) -> str:
    out: list[str] = []
    i = 0
    while i < len(value):
        char = value[i]
        if char != "\\":
            out.append(char)
            i += 1
            continue
        if i + 1 >= len(value):
            break
        escape = value[i + 1]
        if escape == "n":
            out.append("\n")
            i += 2
        elif escape == "r":
            out.append("\r")
            i += 2
        elif escape == "t":
            out.append("\t")
            i += 2
        elif escape == "u" and i + 5 < len(value):
            try:
                out.append(chr(int(value[i + 2 : i + 6], 16)))
                i += 6
            except ValueError:
                out.append(escape)
                i += 2
        elif escape in '"\'`\\':
            out.append(escape)
            i += 2
        else:
            out.append(escape)
            i += 2
    return "".join(out)


_INLINE_RE = re.compile(r"(`[^`\n]+`|\[[^\]]+\]\([^)]+\)|\*\*[^*]+\*\*)")


def _strip_wrapping_quotes(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'`":
        return value[1:-1].strip()
    return value


def _inline_tokens(text: str) -> list[tuple[str, str]]:
    """Split Markdown text into plain runs and inline anchors (code/link/bold)."""
    tokens: list[tuple[str, str]] = []
    position = 0
    for match in _INLINE_RE.finditer(text):
        if match.start() > position:
            tokens.append(("text", text[position : match.start()]))
        raw = match.group(0)
        if raw.startswith("`"):
            tokens.append(("code", raw[1:-1]))
        elif raw.startswith("**"):
            tokens.append(("bold", raw[2:-2]))
        else:
            link = re.match(r"\[([^\]]+)\]", raw)
            tokens.append(("link", link.group(1) if link else raw))
        position = match.end()
    if position < len(text):
        tokens.append(("text", text[position:]))
    return tokens


def _anchors(tokens: list[tuple[str, str]]) -> list[str]:
    return [inner.strip() for kind, inner in tokens if kind != "text"]


def _text_runs(tokens: list[tuple[str, str]]) -> list[str]:
    runs: list[str] = []
    current: list[str] = []
    for kind, inner in tokens:
        if kind == "text":
            current.append(inner)
        else:
            runs.append("".join(current))
            current = []
    runs.append("".join(current))
    return runs


def _align_long_doc(add, source: str, target: str) -> None:
    """Pair a translated long document with its source by paragraph and inline anchors.

    DOM text nodes are split at inline code, links and bold spans.  Pairing the
    plain runs between those anchors gives the reverse layer node-sized keys
    instead of one unusable whole-document key.  Markdown list items become
    separate DOM nodes, so a list block is split line by line.
    """
    src_paragraphs = source.split("\n\n")
    dst_paragraphs = target.split("\n\n")
    if len(src_paragraphs) != len(dst_paragraphs):
        src_paragraphs = source.split("\n")
        dst_paragraphs = target.split("\n")
        if len(src_paragraphs) != len(dst_paragraphs):
            return
    for source_paragraph, target_paragraph in zip(src_paragraphs, dst_paragraphs):
        source_paragraph = source_paragraph.strip()
        target_paragraph = target_paragraph.strip()
        if not source_paragraph or not target_paragraph:
            continue
        source_lines = source_paragraph.split("\n")
        target_lines = target_paragraph.split("\n")
        if len(source_lines) == len(target_lines) and len(source_lines) > 1:
            for source_line, target_line in zip(source_lines, target_lines):
                _align_doc_block(
                    add,
                    _LIST_MARKER_RE.sub("", source_line),
                    _LIST_MARKER_RE.sub("", target_line),
                )
        else:
            _align_doc_block(add, source_paragraph, target_paragraph)


_LIST_MARKER_RE = re.compile(r"^\s*(?:[-*+]|\d+[.)])\s+")


def _align_doc_block(add, source_paragraph: str, target_paragraph: str) -> None:
    source_paragraph = source_paragraph.strip()
    target_paragraph = target_paragraph.strip()
    if not source_paragraph or not target_paragraph:
        return
    # 短段落也只算片段：整段映射可能只有两三个字，不应全局套用到界面。
    add(
        target_paragraph,
        source_paragraph,
        fragment=len(target_paragraph) < 8 or not _HAN_RE.search(target_paragraph),
    )

    def add_fragment(visible: str, source: str, allow_empty: bool = False) -> None:
        add(visible, source, allow_empty=allow_empty, fragment=True)

    source_tokens = _inline_tokens(source_paragraph)
    target_tokens = _inline_tokens(target_paragraph)
    # 锚点内容会被翻译（如链接文字、粗体标题），只要求内联元素的数量和
    # 顺序一致；否则整段只能按整段映射，DOM 在锚点处拆开后无法还原。
    if [kind for kind, _ in source_tokens if kind != "text"] != [
        kind for kind, _ in target_tokens if kind != "text"
    ]:
        return
    # 加粗标题、链接文字是独立的 DOM 节点，也要按内联元素逐对还原。
    source_anchors = [(kind, inner) for kind, inner in source_tokens if kind != "text"]
    target_anchors = [(kind, inner) for kind, inner in target_tokens if kind != "text"]
    for (source_kind, source_inner), (target_kind, target_inner) in zip(
        source_anchors, target_anchors
    ):
        if any(mark in source_inner or mark in target_inner for mark in ("`", "**", "[")):
            continue
        add_fragment(target_inner, source_inner)
    source_runs = _text_runs(source_tokens)
    target_runs = _text_runs(target_tokens)
    if len(target_runs) == len(source_runs) + 1:
        if target_runs[0].strip() and not source_runs[0].strip():
            add_fragment(target_runs[0], "", allow_empty=True)
            target_runs = target_runs[1:]
        elif target_runs[-1].strip() and not source_runs[-1].strip():
            add_fragment(target_runs[-1], "", allow_empty=True)
            target_runs = target_runs[:-1]
    elif len(source_runs) == len(target_runs) + 1:
        if source_runs[0].strip() and not target_runs[0].strip():
            source_runs = source_runs[1:]
        elif source_runs[-1].strip() and not target_runs[-1].strip():
            source_runs = source_runs[:-1]
    if len(target_runs) != len(source_runs):
        return
    for target_run, source_run in zip(target_runs, source_runs):
        if target_run.strip() and not _HAN_RE.search(target_run):
            # 纯中文标点节点（中英文断句位置不同）不要套用整段英文，否则
            # 会把相邻片段的文字重复带进来；按标点本身还原成半角。
            ascii_run = target_run.translate(_ZH_PUNCT_TABLE)
            if ascii_run != target_run:
                add_fragment(target_run, ascii_run)
                continue
        if target_run.strip() and source_run.strip():
            add_fragment(target_run, source_run)
        elif target_run.strip():
            # 中文为可读性补出的连接词（如 “设置为 `false`” 的 “设置为”），
            # 英文源文没有对应片段，切换回英文时应移除。
            add_fragment(target_run, "", allow_empty=True)


_LITERAL_RE = re.compile(
    r'"([^"\n]{1,300})"|\'([^\'\n]{1,300})\'|`([^`\n]{1,300})`'
)


def _js_literals(text: str) -> list[str]:
    return [next(group for group in match.groups() if group is not None) for match in _LITERAL_RE.finditer(text)]


def _add_literal_pairs(add, source: str, target: str) -> None:
    """Pair display literals inside a translated JS code fragment.

    Some hardcoded entries replace an object value or a small expression rather
    than a whole text node (``label:"Live artifacts"``).  The accessible text is
    the literal itself, so pair the quoted literals by position to let the
    English layer restore them.
    """
    source_literals = _js_literals(source)
    target_literals = _js_literals(target)
    if len(source_literals) != len(target_literals):
        return
    for source_literal, target_literal in zip(source_literals, target_literals):
        add(target_literal, source_literal)


def _add_target_object_pairs(add, target: str) -> None:
    """Restore Chinese values in an injected map by their English object keys."""
    for match in re.finditer(
        r'"([^"\n]{1,80})"\s*:\s*"([^"\n]*[㐀-鿿][^"\n]*)"'
        r"|([A-Za-z_$][\w$]{0,60})\s*:\s*\"([^\"\n]*[㐀-鿿][^\"\n]*)\"",
        target,
    ):
        english = match.group(1) or match.group(3)
        chinese = match.group(2) or match.group(4)
        if english and not _HAN_RE.search(english):
            add(chinese, english)


def _normalized_english(value: str) -> str:
    return (
        value.replace("’", "'")
        .replace("‘", "'")
        .replace("“", '"')
        .replace("”", '"')
        .replace("…", "...")
    )


def _reverse_map_for(
    lang_code: str,
) -> tuple[dict[str, str], dict[str, str], list[tuple[str, str]]]:
    mapping: dict[str, str] = {}
    fragments: dict[str, str] = {}
    regex_rules: list[tuple[str, str]] = []
    regex_seen: set[str] = set()

    def add(
        visible: str, source: str, allow_empty: bool = False, fragment: bool = False
    ) -> None:
        # 运行时按文本节点 trim 后查表，键值也必须去掉首尾空白，否则长文档
        # 在加粗/代码锚点两侧的片段永远匹配不上。
        visible = _strip_wrapping_quotes(visible.strip())
        source = _strip_wrapping_quotes(source.strip())
        if not visible or visible == source or not _ZH_TEXT_RE.search(visible):
            return
        if not source and not allow_empty:
            return
        if source and _HAN_RE.search(source):
            return
        # 长文档拆出的短片段、纯标点与“补出的连接词”只在富文本节点内还原，
        # 避免把用户自己的中文标题、项目名或 Artifact 标题改掉。
        if fragment and visible in mapping:
            return
        if not fragment and visible in fragments:
            del fragments[visible]
        bucket = fragments if fragment else mapping
        existing = bucket.get(visible)
        if existing is not None:
            if _normalized_english(existing).casefold() == _normalized_english(source).casefold():
                return
            # 同一中文对应多个英文时保留较短的一个（如 Log out 优先于 Sign out），
            # 不能像旧实现那样直接丢弃，否则英文界面会留下中文。
            if len(source) < len(existing):
                bucket[visible] = source
            return
        bucket[visible] = source

    def add_regex(target: str, source: str) -> None:
        if len(target) > 300 or "\n" in target:
            return
        names = re.findall(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", target)
        if not names or names != re.findall(r"\{([A-Za-z_][A-Za-z0-9_]*)\}", source):
            return
        if re.search(r"\{[^{}]*,[^{}]*\}", target) or re.search(
            r"\{\s*[A-Za-z_]\w*\s*,", target
        ):
            return
        pattern = ""
        replacement = ""
        for part in re.split(r"(\{[A-Za-z_][A-Za-z0-9_]*\})", target):
            if re.fullmatch(r"\{[A-Za-z_][A-Za-z0-9_]*\}", part):
                pattern += "(.+?)"
            else:
                pattern += re.escape(part)
        placeholder_index = 0
        for part in re.split(r"(\{[A-Za-z_][A-Za-z0-9_]*\})", source):
            if re.fullmatch(r"\{[A-Za-z_][A-Za-z0-9_]*\}", part):
                placeholder_index += 1
                replacement += f"${placeholder_index}"
            else:
                replacement += part.replace("$", "$$")
        pattern = "^" + pattern + "$"
        if pattern not in regex_seen:
            regex_seen.add(pattern)
            regex_rules.append((pattern, replacement))

    for source, target in patcher.load_frontend_hardcoded_replacements(lang_code):
        if not isinstance(target, str) or not _HAN_RE.search(target):
            continue
        decoded_source = _decode_js_text(source)
        decoded_target = _decode_js_text(target)
        plain_source = _strip_wrapping_quotes(decoded_source)
        add_regex(decoded_target.strip(), plain_source)
        if patcher.is_plain_ui_text_replacement(plain_source):
            visible = decoded_target.strip()
            if visible and "\n" not in visible and len(visible) <= 300:
                add(visible, plain_source)
                stripped = re.sub(r"\*\*|`", "", visible)
                if stripped != visible:
                    add(stripped, re.sub(r"\*\*|`", "", plain_source))
            # 带 Markdown 内联锚点的文案在 DOM 里会被拆成多个节点，整段键
            # 匹配不上，继续走下面的分段配对。
            if not any(mark in visible for mark in ("[", "`", "**")):
                continue
        if "\n" not in decoded_target and len(decoded_target) <= 1000:
            _add_literal_pairs(add, decoded_source, decoded_target)
            _add_target_object_pairs(add, decoded_target)
        # 设置页长文：按 Markdown/换行拆成与 DOM 文本节点大致对应的片段。
        # 模板字面量里的换行是真实换行，JSON 里才写成 \n，两种都要认。
        if "\n" not in source and not any(
            marker in source for marker in ("\\n", "\\`", "`", "**", "](")
        ):
            continue
        _align_long_doc(add, decoded_source, decoded_target)
    return mapping, fragments, regex_rules

_DYNAMIC_SCRIPT = r"""
;(function(){
if(typeof document==="undefined"||!document.documentElement)return;
var g=globalThis;
if(g.__claudeZhDynamicLayer)return;
g.__claudeZhDynamicLayer=1;
var L=__CLAUDE_ZH_WINDOW_LABEL__;
var EN=/(\d+(?:\.\d+)?\s*[KMG])\s+context window/i;
var ZH=/(\d+(?:\.\d+)?\s*[KMG])\s+(?:上下文窗口|上下文視窗)/;
var initialZh=null;
function isZh(){
  try{var s=localStorage.getItem("spa:locale");if(s)return /^zh/i.test(s)}catch(e){}
  var l=document.documentElement.lang;
  if(l)return /^zh/i.test(l);
  return initialZh===true;
}
function skip(el){
  if(!el)return false;
  if(el.isContentEditable)return true;
  if(!el.closest)return false;
  return !!el.closest('textarea,input,script,style,noscript,pre,code,[data-testid*="message"],[data-testid*="conversation"]');
}
function one(n){
  if(!n||n.nodeType!==3||!n.nodeValue)return;
  var s=n.nodeValue,t=s.trim();
  if(!t)return;
  var r;
  if(isZh()){
    if(t.toLowerCase().indexOf("context window")<0||!EN.test(t))return;
    r=t.replace(EN,"$1 "+L);
  }else{
    if(t.indexOf("上下文窗口")<0&&t.indexOf("上下文視窗")<0)return;
    if(!ZH.test(t))return;
    r=t.replace(ZH,"$1 context window");
  }
  if(r===t)return;
  var i=s.indexOf(t);
  if(i>=0)n.nodeValue=s.slice(0,i)+r+s.slice(i+t.length);
}
function walk(root){
  if(!root)return;
  if(root.nodeType===3){if(!skip(root.parentElement))one(root);return}
  if(root.nodeType!==1||skip(root))return;
  var w=document.createTreeWalker(root,NodeFilter.SHOW_TEXT,null,false),n;
  while((n=w.nextNode())){if(!skip(n.parentElement))one(n)}
}
function rescan(){walk(document.body||document.documentElement)}
new MutationObserver(function(ms){
  for(var i=0;i<ms.length;i++){
    var m=ms[i];
    if(m.type==="characterData"){if(!skip(m.target.parentElement))one(m.target)}
    else{for(var j=0;j<m.addedNodes.length;j++){var n=m.addedNodes[j];if(n.nodeType===1||n.nodeType===3)walk(n)}}
  }
}).observe(document.documentElement,{subtree:true,childList:true,characterData:true});
new MutationObserver(rescan).observe(document.documentElement,{attributes:true,attributeFilter:["lang"]});
window.addEventListener("storage",function(e){if(!e.key||e.key==="spa:locale")rescan()});
var api=g["claude.hybrid"]&&g["claude.hybrid"].DesktopIntl;
function boot(){rescan()}
if(api&&api.getInitialLocale){
  try{api.getInitialLocale().then(function(r){
    var l=r&&(r.locale||r.language);
    if(l)initialZh=/^zh/i.test(String(l));
    boot();
  },boot)}catch(e){boot()}
}else boot();
})();
"""

_WINDOW_LABELS = {
    "zh-CN": "上下文窗口",
    "zh-TW": "上下文視窗",
    "zh-HK": "上下文視窗",
}


def install_dynamic_ui_layer(work: Path, lang_code: str) -> None:
    """中文界面下补译服务端下发的动态文案（如 “500K context window”）。"""
    label = _WINDOW_LABELS.get(lang_code)
    if label is None:
        return
    assets = work / "assets" / "v1"
    candidates = sorted(assets.glob("shared-0-*.js"))
    if not candidates:
        return
    path = candidates[0]
    text = path.read_text(encoding="utf-8")
    if "g.__claudeZhDynamicLayer=1" in text:
        return
    payload = _DYNAMIC_SCRIPT.replace(
        "__CLAUDE_ZH_WINDOW_LABEL__",
        json.dumps(label, ensure_ascii=False),
    )
    path.write_text(text.rstrip() + "\n" + payload, encoding="utf-8")
    log(f"已注入动态文案补译层: {path.name}（context window → {label}）")


REVERSE_LAYER_MARKER = "g.__claudeZhReverseLocaleLayer=1"
# 预生成资源在注入后会一直留在前端 chunk 里；重复安装时硬编码替换必须跳过
# 这一段，否则映射里的英文源串会被再次替换，破坏幂等。
REVERSE_LAYER_BEGIN = "// __claudeZhReverseLocale:BEGIN__"
REVERSE_LAYER_END = "// __claudeZhReverseLocale:END__"


def build_reverse_payload(lang_code: str) -> tuple[str, int, int, int]:
    """构建可独立注入的英文反向还原层脚本，返回 (脚本, 普通映射, 片段, 规则) 数。"""
    mapping, fragments, regex_rules = _reverse_map_for(lang_code)
    if not mapping and not fragments and not regex_rules:
        return "", 0, 0, 0

    def encode(value: object) -> str:
        # U+2028/U+2029 是 JS 源码里的换行符，JSON 必须写成转义形式。
        return json.dumps(value, ensure_ascii=False, separators=(",", ":")).replace(
            "\u2028", "\\u2028"
        ).replace("\u2029", "\\u2029")

    payload = (
        _REVERSE_SCRIPT.replace("__CLAUDE_ZH_REVERSE_MAP__", encode(mapping))
        .replace("__CLAUDE_ZH_REVERSE_FRAGMENTS__", encode(fragments))
        .replace("__CLAUDE_ZH_REVERSE_REGEX__", encode(regex_rules))
    )
    return payload, len(mapping), len(fragments), len(regex_rules)


def install_reverse_locale_layer(work: Path, lang_code: str) -> None:
    """英文界面下把静态汉化过的 DOM 文本还原为英文，避免切语言后残留中文。"""
    assets = work / "assets" / "v1"
    candidates = sorted(assets.glob("shared-0-*.js"))
    if not candidates:
        log("未找到 shared-0 chunk，跳过英文界面反向还原层。")
        return
    payload, mapping_count, fragment_count, rule_count = build_reverse_payload(lang_code)
    if not payload:
        return
    path = candidates[0]
    text = path.read_text(encoding="utf-8")
    if REVERSE_LAYER_MARKER in text:
        return
    path.write_text(text.rstrip() + "\n" + payload, encoding="utf-8")
    log(
        f"已注入英文界面反向还原层: {path.name}"
        f"（{mapping_count} 条，长文片段 {fragment_count} 条，模板规则 {rule_count} 条）"
    )


def patch(resources: Path, lang: str, output: Path | None = None) -> None:
    target_code = TARGET_CODES[lang]
    # 词表来源必须是用户选择的变体：zh-TW 与 zh-HK 都输出 zh-Hant，但两者词表
    # 差异很大（繁体/香港用语），不能用 target_code 反查资源。
    source_code = lang
    mode, bundle = find_frontend_bundle(resources)
    log(f"前端布局: {mode} ({bundle})")
    log(f"语言: {lang} -> {target_code}（词表来源 frontend-{source_code}.json）")

    temp_root = Path(tempfile.mkdtemp(prefix="claude-zh-linux."))
    try:
        work = temp_root / "ion-dist"
        if mode == "asar":
            unpacked: set[str] = set()
            patcher.extract_asar(bundle, work, unpacked)
            log(f"已解包 ion-dist.asar（{len(unpacked)} 个 unpacked 文件）")
        else:
            shutil.copytree(bundle, work)
            unpacked = set()

        fake_app = temp_root / "Claude.app"
        fake_resources = fake_app / "Contents" / "Resources"
        fake_resources.mkdir(parents=True)
        (fake_resources / "ion-dist").symlink_to(work, target_is_directory=True)

        patcher.patch_language_whitelist(fake_app, target_code)
        if patcher.patch_frontend_index_html_file(work / "index.html", lang, target_code):
            log(f"已更新前端 index.html 默认语言: {target_code}")
        frame_messages = patcher.install_frame_shell_locale_in(work, source_code, target_code)
        if frame_messages:
            log(f"已安装 frame-shell 词表 {target_code}: {frame_messages} 条")
        translated, fallback = merge_catalog(
            work / "i18n" / "en-US.json",
            patcher.RESOURCES / f"frontend-{source_code}.json",
            work / "i18n" / f"{target_code}.json",
        )
        log(
            f"已合并前端词表 {target_code}: {translated} 条已翻译，"
            f"{fallback} 条保留英文"
        )
        js_only = merge_js_only_messages(
            work / "i18n" / f"{target_code}.json",
            patcher.RESOURCES / f"frontend-js-{source_code}.json",
        )
        if js_only:
            log(f"已注入仅存在于 JS 的前端词条 {target_code}: {js_only} 条")

        dynamic_source = patcher.RESOURCES / f"dynamic-{source_code}.json"
        dynamic_en = work / "i18n" / "dynamic" / "en-US.json"
        if dynamic_en.exists():
            d_translated, d_fallback = merge_catalog(
                dynamic_en,
                dynamic_source,
                work / "i18n" / "dynamic" / f"{target_code}.json",
            )
            log(
                f"已合并 dynamic 词表 {target_code}: {d_translated} 条已翻译，"
                f"{d_fallback} 条保留英文"
            )

        statsig_dir = work / "i18n" / "statsig"
        if statsig_dir.is_dir() and (statsig_dir / "en-US.json").exists():
            s_translated, s_fallback = merge_catalog(
                statsig_dir / "en-US.json",
                patcher.RESOURCES / f"statsig-{source_code}.json",
                statsig_dir / f"{target_code}.json",
            )
            log(
                f"已合并 statsig 词表 {target_code}: {s_translated} 条已翻译，"
                f"{s_fallback} 条保留英文"
            )

        merged_frontend = patcher.load_json(work / "i18n" / f"{target_code}.json")
        install_overrides(work, target_code, merged_frontend)
        patcher.patch_hardcoded_frontend_strings(fake_app, source_code)
        install_reverse_locale_layer(work, source_code)
        install_dynamic_ui_layer(work, source_code)

        hits = verify_work_dir(work, target_code)
        log(f"语言白名单已注册 {target_code}（{hits} 处）")

        destination = output or bundle
        if mode == "asar":
            temporary = temp_root / "ion-dist.asar"
            patcher.build_asar(work, temporary, unpacked)
            data = temporary.read_bytes()
            _size, _header_string, header = patcher.read_asar_header(data, temporary)
            paths = {relative for relative, _entry in patcher.walk_asar_entries(header)}
            if f"i18n/{target_code}.json" not in paths or not any(
                path.startswith("assets/") and path.endswith(".js") for path in paths
            ):
                raise SystemExit("重新打包后的 ion-dist.asar 未通过结构校验。")
            destination.parent.mkdir(parents=True, exist_ok=True)
            staged = destination.with_name(destination.name + ".zh-cn-new")
            shutil.copy2(temporary, staged)
            os.replace(staged, destination)
        else:
            if destination == bundle:
                staged = temp_root / "ion-dist-new"
                shutil.copytree(work, staged)
                shutil.rmtree(bundle)
                shutil.move(str(staged), str(bundle))
            else:
                if destination.exists():
                    shutil.rmtree(destination)
                shutil.copytree(work, destination)

        log(f"完成: {destination}")
    finally:
        shutil.rmtree(temp_root, ignore_errors=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="Install Chinese frontend catalogs into Linux Claude Desktop.")
    parser.add_argument("--resources", type=Path, required=True, help="Claude Desktop 的 resources 目录")
    parser.add_argument("--lang", choices=sorted(TARGET_CODES), help="要安装的仓库语言代码")
    parser.add_argument("--output", type=Path, help="输出路径（asar 文件；目录布局时为目录）")
    action = parser.add_mutually_exclusive_group()
    action.add_argument(
        "--check-patched",
        action="store_true",
        help="仅检查当前前端是否已被本补丁修改，已修改时退出码为 0",
    )
    action.add_argument("--desktop-status", action="store_true", help="输出 app.asar 状态、原始摘要和当前摘要")
    action.add_argument("--patch-desktop", action="store_true", help="从原始 app.asar 生成壳层补丁")
    action.add_argument("--record-desktop-patch", type=Path, metavar="PATCHED_ASAR", help="记录即将安装的壳层补丁")
    parser.add_argument("--desktop-state", type=Path, help="壳层补丁状态文件")
    parser.add_argument("--expected-desktop-sha256", help="记录补丁前需要匹配的当前 app.asar 摘要")
    args = parser.parse_args()

    resources = args.resources.resolve()
    if not resources.is_dir():
        raise SystemExit(f"资源目录不存在: {resources}")

    if args.desktop_status:
        print(*desktop_status(resources / "app.asar", args.desktop_state))
        return 0

    if args.record_desktop_patch is not None:
        if args.desktop_state is None or not args.expected_desktop_sha256:
            parser.error("--record-desktop-patch requires --desktop-state and --expected-desktop-sha256")
        record_desktop_patch(resources / "app.asar", args.record_desktop_patch,
                             args.desktop_state, args.expected_desktop_sha256)
        return 0

    if args.patch_desktop:
        source = resources / "app.asar"
        if not args.lang or args.output is None or args.output.resolve() == source.resolve():
            parser.error("--patch-desktop requires --lang and a separate --output path")
        patch_desktop(source, args.lang, args.output)
        return 0

    if args.check_patched:
        patched = is_patched(resources)
        print("patched" if patched else "clean")
        return 0 if patched else 1

    if not args.lang:
        parser.error("--lang is required unless --check-patched is used")
    patch(resources, args.lang, args.output)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
