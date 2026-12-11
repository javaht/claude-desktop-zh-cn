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
_REVERSE_SCRIPT = r"""
;(function(){
if(typeof document==="undefined"||!document.documentElement)return;
var g=globalThis;
if(g.__claudeZhReverseLocaleLayer)return;
g.__claudeZhReverseLocaleLayer=1;
var M=__CLAUDE_ZH_REVERSE_MAP__;
var A=["title","aria-label","placeholder","alt"];
var started=false,reloading=false;
function isZh(){return /^zh/i.test(document.documentElement.lang||"")}
function skip(el){
  if(!el)return false;
  if(el.isContentEditable)return true;
  if(!el.closest)return false;
  return !!el.closest('textarea,input,script,style,noscript,[data-testid*="message"],[data-testid*="conversation"]');
}
function one(n){
  if(!n||!n.nodeValue)return;
  var s=n.nodeValue,t=s.trim();
  if(!t)return;
  var e=M[t];
  if(e===undefined||e===t)return;
  var i=s.indexOf(t);
  if(i<0)return;
  n.nodeValue=s.slice(0,i)+e+s.slice(i+t.length);
}
function walk(root){
  if(!started||isZh()||!root)return;
  if(root.nodeType===3){one(root);return}
  if(root.nodeType!==1||skip(root))return;
  var w=document.createTreeWalker(root,NodeFilter.SHOW_TEXT,null,false),n;
  while((n=w.nextNode())){if(!skip(n.parentElement))one(n)}
  var es=root.querySelectorAll("*");
  for(var i=0;i<es.length;i++){
    var el=es[i];if(skip(el))continue;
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
  if(isZh()){if(started&&!reloading){reloading=true;location.reload()}}
  else start();
}
new MutationObserver(onLang).observe(document.documentElement,{attributes:true,attributeFilter:["lang"]});
new MutationObserver(function(ms){
  if(!started||isZh())return;
  for(var i=0;i<ms.length;i++){
    var m=ms[i];
    if(m.type==="characterData"){if(!skip(m.target.parentElement))one(m.target)}
    else{for(var j=0;j<m.addedNodes.length;j++){var n=m.addedNodes[j];if(n.nodeType===1||n.nodeType===3)walk(n)}}
  }
}).observe(document.documentElement,{subtree:true,childList:true,characterData:true});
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


def _visible_text_segments(text: str) -> list[str]:
    text = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", text)
    parts = re.split(r"(\*\*|`|\n)", text)
    return [part.strip() for part in parts if part and part not in ("**", "`", "\n") and part.strip()]


def _normalized_english(value: str) -> str:
    return (
        value.replace("’", "'")
        .replace("‘", "'")
        .replace("“", '"')
        .replace("”", '"')
        .replace("…", "...")
    )


def _reverse_map_for(lang_code: str) -> dict[str, str]:
    mapping: dict[str, str | None] = {}

    def add(visible: str, source: str) -> None:
        visible = visible.strip()
        source = source.strip()
        if not visible or not source or visible == source:
            return
        if visible in mapping and mapping[visible] is not None:
            if _normalized_english(mapping[visible] or "") != _normalized_english(source):
                mapping[visible] = None
            return
        mapping[visible] = source

    for source, target in patcher.load_frontend_hardcoded_replacements(lang_code):
        if not isinstance(target, str) or not _HAN_RE.search(target):
            continue
        if patcher.is_plain_ui_text_replacement(source):
            visible = _decode_js_text(target).strip()
            if visible and "\n" not in visible and len(visible) <= 300:
                add(visible, source)
                stripped = re.sub(r"\*\*|`", "", visible)
                if stripped != visible:
                    add(stripped, re.sub(r"\*\*|`", "", source))
            continue
        # 设置页长文：按 Markdown/换行拆成与 DOM 文本节点大致对应的片段。
        if not any(marker in source for marker in ("\\n", "\\`", "**", "](")):
            continue
        decoded_source = _decode_js_text(source)
        decoded_target = _decode_js_text(target)
        source_segments = _visible_text_segments(decoded_source)
        target_segments = _visible_text_segments(decoded_target)
        if len(source_segments) != len(target_segments):
            continue
        for visible, original in zip(target_segments, source_segments):
            if (
                len(visible) >= 6
                and _HAN_RE.search(visible)
                and "{" not in visible
                and "}" not in visible
                and len(visible) <= 300
            ):
                add(visible, original)
    return {key: value for key, value in mapping.items() if value is not None}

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


def install_reverse_locale_layer(work: Path, lang_code: str) -> None:
    """英文界面下把静态汉化过的 DOM 文本还原为英文，避免切语言后残留中文。"""
    assets = work / "assets" / "v1"
    candidates = sorted(assets.glob("shared-0-*.js"))
    if not candidates:
        log("未找到 shared-0 chunk，跳过英文界面反向还原层。")
        return
    mapping = _reverse_map_for(lang_code)
    if not mapping:
        return
    path = candidates[0]
    text = path.read_text(encoding="utf-8")
    if "g.__claudeZhReverseLocaleLayer=1" in text:
        return
    encoded = json.dumps(mapping, ensure_ascii=False, separators=(",", ":"))
    encoded = encoded.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    payload = _REVERSE_SCRIPT.replace("__CLAUDE_ZH_REVERSE_MAP__", encoded)
    path.write_text(text.rstrip() + "\n" + payload, encoding="utf-8")
    log(f"已注入英文界面反向还原层: {path.name}（{len(mapping)} 条）")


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
