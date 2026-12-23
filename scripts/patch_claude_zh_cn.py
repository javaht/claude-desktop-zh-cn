#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
One-click zh-CN patcher for Claude Desktop on macOS.

What it does:
1. Copies /Applications/Claude.app to a temporary working app.
2. Adds zh-CN to Claude Desktop's language whitelist.
3. Installs Chinese desktop-shell and frontend i18n resources.
4. Sets the current user's Claude config locale to zh-CN.
5. Moves the original app to a timestamped backup and installs the patched app.

Run from this folder:
    sudo /usr/bin/python3 scripts/patch_claude_zh_cn.py --user-home "$HOME"
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import plistlib
import re
import shutil
import subprocess
import struct
import sys
import tempfile
import time
from pathlib import Path
from typing import Any


APP_DEFAULT = Path("/Applications/Claude.app")
ROOT = Path(__file__).resolve().parent.parent
RESOURCES = ROOT / "resources"
BACKUP_GLOB = "Claude.backup-before-zh-CN-*.app"

APP_ASAR_REL = Path("Contents/Resources/app.asar")
ELECTRON_FRAMEWORK_REL = Path("Contents/Frameworks/Electron Framework.framework/Versions/A/Electron Framework")
# Electron 37+ 在 macOS 的 Electron Framework 里预埋字典摘要槽位（sentinel + used + version + SHA256），
# 运行时用它校验整个 ElectronAsarIntegrity 字典未被篡改；改动字典后必须同步更新该槽位。
INTEGRITY_DIGEST_SENTINEL = b"AGbevlPCksUGKNL8TSn7wGmJEuJsXb2A"
# Claude 4.29 起前端整体打包为 ion-dist.asar；更早版本是 ion-dist 目录。
FRONTEND_ASAR_REL = Path("Contents/Resources/ion-dist.asar")
FRONTEND_DIR_REL = Path("Contents/Resources/ion-dist")
FRONTEND_I18N_REL = FRONTEND_DIR_REL / "i18n"
FRONTEND_ASSETS_REL = FRONTEND_DIR_REL / "assets/v1"
FRONTEND_PROBE_NEEDLE = '"en-US","de-DE","fr-FR","ko-KR","ja-JP"'
DESKTOP_RESOURCES_REL = Path("Contents/Resources")
ASAR_INTEGRITY_BLOCK_SIZE = 4 * 1024 * 1024
# 纯小写单词（hours、tokens、matches……）在打包后的 JS 里几乎都是对象键、枚举值或
# 状态值，而不是可见文案；静态替换会改坏程序逻辑（例如用量图表按 "tokens" 取指标，
# 被改成 "令牌" 后读 undefined.daily 使会话页整页崩溃）。这类词条只走在线 DOM 翻译。
STRUCTURAL_JS_IDENTIFIER_RE = re.compile(r"[a-z][A-Za-z0-9_]*")
# 结构性字面量跳过列表：兼作图标名、按键映射、事件后缀、枚举值或核心标识符的高危单词（#193, #204, #205, #206）。
# 这些短词在前端 bundle 中几乎都承担程序逻辑（图标字形查询、按键事件处理、动画状态、无障碍节点判断等），
# 真正的可见文案全部由官方 i18n（React Intl defaultMessage）映射翻译，静态替换只会破坏运行时。
STRUCTURAL_JS_LITERAL_REPLACEMENTS = {
    '"Search"',
    "Search",
    '"Add"',
    "Add",
    '"Copy"',
    "Copy",
    '"Check"',
    "Check",
    '"Tasks"',
    "Tasks",
    '"Settings"',
    "Settings",
    '"Command"',
    "Command",
    '"Cancel"',
    "Cancel",
    '"Sort"',
    "Sort",
    '"Voice"',
    "Voice",
    '"Default"',
    "Default",
    '"Arguments"',
    "Arguments",
    '"Normal"',
    "Normal",
    '"All"',
    "All",
    '"Application"',
    "Application",
    '"Medium"',
    "Medium",
    '"Motion"',
    "Motion",
    '"Thinking"',
    "Thinking",
    '"Verbose"',
    "Verbose",
}
# 结构上下文保护：除 KEY:"X" 直接形式外，还需覆盖压缩代码里同样把值当图标名/枚举名
# 使用的写法（缺一不可，否则字符串被译成中文后按名查图标表失败，按钮渲染成空白方块）：
#   icon:i="Add"            解构默认值
#   icon:f?"Add":void 0     三元第一分支（条件可含 ===、void 0 等，如 icon:t===void 0?）
#   icon:d?"Check":"Copy"   三元第二分支（允许嵌套链 icon:a?"B":c?"Check":"Copy"）
#   icon:e.length===0?"A":"B"  复杂条件
#   icon:c}=e;h=c===void 0?"Add":c  解构别名默认值与空值合并（#204）
# 键名用 [\w$-]*[Ii]con(?:Name)? 覆盖 Icon、primaryActionCompactIcon、openIcon、
# triggerIcon 等大小写与复合形态。条件原子排除 ? : , ; { } 与引号（引号仅允许成对的
# 短字符串），避免吞掉后续属性导致紧跟其后的 title:"X" 等正常文案被误保护。
_STRUCTURAL_COND = (
    r"(?:(?:[^?:\"'`,;{}]|\"[^\"]{0,60}\"|'[^']{0,60}'|`[^`]{0,60}`){1,120}?)"
)
_STRUCTURAL_QUOTED = r"(?:\"[^\"]{0,80}\"|'[^']{0,80}'|`[^`]{0,80}`)"
STRUCTURAL_JS_LITERAL_CONTEXT_RE = re.compile(
    r"(?<![A-Za-z0-9_$-])"
    r"(?:as|component|displayName|glyph|[\w$-]*[Ii]con(?:Name)?|name|role|type)"
    r"\s*[:=]\s*"
    r"(?:(?:"
    + _STRUCTURAL_COND
    + r"\?\??\s*"
    + _STRUCTURAL_QUOTED
    + r"\s*:\s*)*)"
    r"(?:"
    + _STRUCTURAL_COND
    + r"(?:\?\??)?\s*)?(?:=\s*)?$"
)
STRUCTURAL_JS_ALIAS_CONTEXT_RE = re.compile(
    r"(?<![A-Za-z0-9_$-])[\w$-]*[Ii]con(?:Name)?\s*:\s*(?P<alias>[A-Za-z0-9_$]+)\b"
    r".*?"
    r"(?:=\s*(?P=alias)\s*===\s*void 0\s*\?\s*"
    r"|=\s*(?P=alias)\s*!==\s*void 0\s*\?\s*(?P=alias)\s*:\s*"
    r"|(?<![A-Za-z0-9_$-])(?P=alias)\s*\?\?\s*)$"
)


def log(message: str) -> None:
    print(message, flush=True)


def elapsed_since(start: float) -> str:
    return f"{time.perf_counter() - start:.1f}s"

LANG_LIST_RE = re.compile(
    r'\["en-US","de-DE","fr-FR","ko-KR","ja-JP","es-419","es-ES","it-IT","hi-IN","pt-BR","id-ID"'
    r'(?:(?:,"zh-CN")|(?:,"zh-TW")|(?:,"zh-HK")|(?:,"zh-Hans")|(?:,"zh-Hant"))*\]'
)
BASE_LANGUAGE_LIST = '["en-US","de-DE","fr-FR","ko-KR","ja-JP","es-419","es-ES","it-IT","hi-IN","pt-BR","id-ID"'

# 官方 Claude Desktop 使用 BCP-47 代码 zh-Hans / zh-Hant（桌面壳层词库只有这两种）；
# 仓库词表仍按 zh-CN / zh-TW / zh-HK 维护，这里做资源查找用的别名。
RESOURCE_LANG_ALIASES = {
    "zh-Hans": "zh-CN",
    "zh-Hant": "zh-TW",
}

RUNTIME_LOCALE_MAP = {
    "zh-CN": "zh-Hans",
    "zh-TW": "zh-Hant",
    "zh-HK": "zh-Hant",
}

INDEX_HTML_DEFAULT_LOCALE_START = "/*__claudeZhDefaultLocaleStart*/"
INDEX_HTML_DEFAULT_LOCALE_END = "/*__claudeZhDefaultLocaleEnd*/"
INDEX_HTML_DEFAULT_LOCALE_RE = re.compile(
    r"<script>\s*/\*__claudeZhDefaultLocaleStart\*/[\s\S]*?/\*__claudeZhDefaultLocaleEnd\*/\s*</script>",
)


def resolve_runtime_locale(app: Path, lang_code: str) -> str:
    """Resolve the runtime locale code supported by *app* (zh-Hans/zh-Hant on 5.x+)."""
    mapped = RUNTIME_LOCALE_MAP.get(lang_code, lang_code)
    if mapped == lang_code:
        return lang_code
    app_asar = app / APP_ASAR_REL
    if not app_asar.is_file():
        return lang_code
    try:
        data = app_asar.read_bytes()
        _header_size, _header_string, header = read_asar_header(data, app_asar)
        if asar_entry(header, f"resources/i18n/{mapped}.json") is not None:
            return mapped
    except Exception:
        return lang_code
    return lang_code


def resource_language_code(lang_code: str) -> str:
    """Map a runtime locale code to the repository resource suffix."""
    return RESOURCE_LANG_ALIASES.get(lang_code, lang_code)


def get_language_config(lang_code: str) -> dict[str, Any]:
    """Return file paths and settings for the given language code."""
    resource_code = resource_language_code(lang_code)
    return {
        "lang_code": lang_code,
        "frontend_translation": RESOURCES / f"frontend-{resource_code}.json",
        "frontend_hardcoded": RESOURCES / f"frontend-hardcoded-{resource_code}.json",
        "desktop_translation": RESOURCES / f"desktop-{resource_code}.json",
        "localizable_strings": RESOURCES / f"Localizable-{resource_code}.strings" if (RESOURCES / f"Localizable-{resource_code}.strings").exists() else RESOURCES / "Localizable.strings",
        "statsig_translation": RESOURCES / f"statsig-{resource_code}.json",
        "label": {
            "zh-CN": "简体中文",
            "zh-TW": "繁體中文（台灣）",
            "zh-HK": "繁體中文（香港）",
            "zh-Hans": "简体中文",
            "zh-Hant": "繁體中文",
        }.get(lang_code, lang_code),
    }


def run(cmd: list[str], *, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=check)


def load_json(path: Path) -> Any:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
        f.write("\n")
    os.replace(tmp, path)


def require_file(path: Path) -> None:
    if not path.exists():
        raise SystemExit(f"Missing required file: {path}")


def read_entitlements(path: Path) -> str:
    return run(["codesign", "-d", "--entitlements", "-", str(path)], check=False).stdout


def load_entitlements(path: Path) -> dict[str, Any]:
    result = subprocess.run(
        ["codesign", "-d", "--entitlements", ":-", str(path)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    stdout = result.stdout.rstrip(b"\x00")
    if result.returncode != 0 or not stdout.strip():
        return {}
    try:
        data = plistlib.loads(stdout)
    except Exception:
        return {}
    return data if isinstance(data, dict) else {}


def require_virtualization_entitlement(app: Path) -> None:
    entitlements = read_entitlements(app)
    if "com.apple.security.virtualization" not in entitlements:
        raise SystemExit(
            "Claude.app does not have the required virtualization entitlement. "
            "Restore or reinstall the official Claude.app first, then run this patcher again."
        )


def quit_claude() -> None:
    run(["osascript", "-e", 'tell application "Claude" to quit'], check=False)


def copy_app(src: Path, dst: Path) -> None:
    if dst.exists():
        shutil.rmtree(dst)
    start = time.perf_counter()
    log(f"Copying app to temporary workspace: {dst}")
    run(["ditto", str(src), str(dst)])
    log(f"Copied app to temporary workspace in {elapsed_since(start)}")


def find_frontend_assets_dir(app: Path) -> Path | None:
    """Locate the frontend JS bundle directory under the app.

    已知布局（Claude 2.x 至 2.31226.1）是 Contents/Resources/ion-dist/assets/v1；
    新版本若改名或换层级，则在 ion-dist 下递归查找：优先返回命中语言白名单锚点
    的目录（前端主 bundle），其次含 index-*.js 的目录，避免误选 worker 等辅助
    JS 目录（issue #196 同类风险的 Mac 侧防线）。
    """
    known = app / FRONTEND_ASSETS_REL
    if any(known.glob("*.js")):
        return known

    ion_dist = app / "Contents/Resources/ion-dist"
    if not ion_dist.is_dir():
        return None

    needle_hits: list[Path] = []
    index_dirs: list[Path] = []
    for js_path in sorted(ion_dist.rglob("*.js")):
        if not js_path.is_file():
            continue
        if js_path.name.startswith("index-") and js_path.parent not in index_dirs:
            index_dirs.append(js_path.parent)
        if js_path.parent not in needle_hits:
            try:
                if FRONTEND_PROBE_NEEDLE in js_path.read_text(encoding="utf-8"):
                    needle_hits.append(js_path.parent)
            except (OSError, UnicodeDecodeError):
                continue

    if needle_hits:
        return needle_hits[0]
    if index_dirs:
        return index_dirs[0]
    return None


def patch_language_whitelist(app: Path, lang_code: str) -> Path:
    assets_dir = find_frontend_assets_dir(app)
    if assets_dir is None:
        raise SystemExit(
            f"Cannot find frontend JS bundle under {app / 'Contents/Resources/ion-dist'} "
            f"(looked for {FRONTEND_ASSETS_REL} and any index bundle with the language whitelist)"
        )
    candidates = sorted(assets_dir.glob("*.js"))

    replacement = f'{BASE_LANGUAGE_LIST},"{lang_code}"]'

    patched_files: list[Path] = []
    for path in candidates:
        text = path.read_text(encoding="utf-8")
        if LANG_LIST_RE.search(text):
            # Claude 2.9939.2 起有多份语言白名单（导航语言解析与语言可用性校验各一份），
            # 必须全部补上，漏一份该路径就会把 zh 回退成 en-US。4.16336 起这两份被拆进
            # 不同 chunk（shared-123 与 shared-62），不能只补第一个命中的文件。
            # 正则会吞掉已存在的 zh 项，重复运行是幂等的。
            patched, occurrences = LANG_LIST_RE.subn(replacement, text)
            path.write_text(patched, encoding="utf-8")
            patched_files.append(path)
            print(f"Patched language whitelist: {path.name} ({occurrences} occurrence(s))")

    if not patched_files:
        raise SystemExit("Could not patch language whitelist. Claude's bundle format may have changed.")
    return patched_files[0]


def patch_language_display_names(app: Path) -> None:
    assets_dir = find_frontend_assets_dir(app)
    if assets_dir is None:
        raise SystemExit(
            f"Cannot find frontend JS bundle under {app / 'Contents/Resources/ion-dist'}"
        )
    candidates = sorted(assets_dir.glob("index-*.js"))
    if not candidates:
        raise SystemExit(f"Cannot find frontend index bundle in {assets_dir}")

    marker = "__claudeZhLabelPatch"
    patch = ';(()=>{const e=Intl.DisplayNames&&Intl.DisplayNames.prototype;if(!e||e.__claudeZhLabelPatch)return;const n=e.of;e.of=function(e){const t=String(e);return t==="zh-CN"||t==="zh-Hans"?"简体中文":t==="zh-HK"?"繁體中文（香港）":t==="zh-TW"?"繁體中文（台灣）":t==="zh-Hant"?"繁體中文":n.call(this,e)},Object.defineProperty(e,"__claudeZhLabelPatch",{value:!0})})();'
    for path in candidates:
        text = path.read_text(encoding="utf-8")
        if marker in text:
            print(f"Language display names already patched: {path.name}")
            continue
        path.write_text(text + patch, encoding="utf-8")
        print(f"Patched language display names: {path.name}")


def build_index_html_default_locale_script(lang_code: str, runtime_locale: str) -> str:
    target_json = json.dumps(runtime_locale, ensure_ascii=False)
    stamp_json = json.dumps(f"{runtime_locale}:{lang_code}", ensure_ascii=False)
    body = (
        f"(()=>{{try{{var k=\"__claude_zh_patch_locale__\",t={target_json},s={stamp_json},"
        "c=localStorage.getItem(\"spa:locale\");"
        "if(localStorage.getItem(k)!==s||!c||(c!==t&&(c===\"zh-CN\"||c===\"zh-TW\"||c===\"zh-HK\"||c===\"zh-Hans\"||c===\"zh-Hant\"))){"
        "localStorage.setItem(k,s);localStorage.setItem(\"spa:locale\",t);localStorage.removeItem(\"spa:locale-source\")}"
        "}catch{}})()"
    )
    return f"<script>{INDEX_HTML_DEFAULT_LOCALE_START}{body}{INDEX_HTML_DEFAULT_LOCALE_END}</script>"


def patch_frontend_index_html_file(
    index_html: Path, lang_code: str, runtime_locale: str | None = None
) -> bool:
    if not index_html.is_file():
        return False
    target_locale = runtime_locale or lang_code
    text = index_html.read_text(encoding="utf-8")
    updated = LANG_LIST_RE.sub(f'{BASE_LANGUAGE_LIST},"{target_locale}"]', text)

    script_tag = build_index_html_default_locale_script(lang_code, target_locale)
    if INDEX_HTML_DEFAULT_LOCALE_RE.search(updated):
        updated = INDEX_HTML_DEFAULT_LOCALE_RE.sub(lambda _m: script_tag, updated, count=1)
    elif re.search(r"<head\b|<script\b", updated, re.IGNORECASE):
        charset_match = re.search(r"<meta\b[^>]*charset\s*=[^>]*>", updated, re.IGNORECASE)
        if charset_match is not None:
            pos = charset_match.end()
            updated = updated[:pos] + script_tag + updated[pos:]
        else:
            head_match = re.search(r"<head\b[^>]*>", updated, re.IGNORECASE)
            if head_match is not None:
                pos = head_match.end()
                updated = updated[:pos] + script_tag + updated[pos:]
            else:
                updated = script_tag + updated

    if updated == text:
        return False
    index_html.write_text(updated, encoding="utf-8")
    return True


def patch_frontend_index_html(
    app: Path, lang_code: str, runtime_locale: str | None = None
) -> bool:
    index_html = app / FRONTEND_DIR_REL / "index.html"
    changed = patch_frontend_index_html_file(index_html, lang_code, runtime_locale)
    if changed:
        print(f"Patched frontend index.html default locale: {runtime_locale or lang_code}")
    return changed


def install_frame_shell_locale_in(
    frontend_dir: Path, resource_code: str, runtime_locale: str
) -> int:
    """Install the frame-shell catalog and register it in the shipped meta list."""
    html = frontend_dir / "frame-shell.html"
    resource_code = resource_language_code(resource_code)
    source = RESOURCES / f"frame-shell-{resource_code}.json"
    if not html.is_file() or not source.is_file():
        return 0
    messages = load_json(source)
    if not isinstance(messages, dict):
        raise SystemExit(f"frame-shell 词表格式不受支持: {source}")

    text = html.read_text(encoding="utf-8")
    meta = re.search(r'<meta name="frame-shell-i18n"([^>]*)>', text)
    if meta is None:
        # 没有注册锚点时不要留下没人读取的词表文件。
        return 0
    attrs = meta.group(1)

    def attributes(name: str) -> list[str]:
        match = re.search(rf'{name}="([^"]*)"', attrs)
        return [item for item in (match.group(1).split(",") if match else []) if item]

    shipped = attributes("data-shipped")
    catalogs = [item for item in attributes("data-catalogs") if not item.startswith(runtime_locale + ":")]
    if runtime_locale not in shipped:
        shipped.append(runtime_locale)
    target = frontend_dir / "i18n" / "frame-shell" / f"{runtime_locale}.json"
    save_json(target, messages)
    digest = hashlib.sha256(target.read_bytes()).hexdigest()[:8]
    catalogs.append(f"{runtime_locale}:{digest}")
    updated_attrs = attrs
    for name, values in (("data-shipped", shipped), ("data-catalogs", catalogs)):
        value = ",".join(values)
        if re.search(rf'{name}="[^"]*"', updated_attrs):
            updated_attrs = re.sub(rf'{name}="[^"]*"', f'{name}="{value}"', updated_attrs)
        else:
            updated_attrs += f' {name}="{value}"'
    updated = text[: meta.start(1)] + updated_attrs + text[meta.end(1):]
    if updated != text:
        html.write_text(updated, encoding="utf-8")
    return len(messages)


def load_frontend_hardcoded_replacements(lang_code: str) -> list[tuple[str, str]]:
    path = get_language_config(lang_code)["frontend_hardcoded"]
    require_file(path)
    data = load_json(path)
    if not isinstance(data, list):
        raise SystemExit(f"Unsupported hardcoded frontend replacement JSON shape: {path}")

    replacements: list[tuple[str, str]] = []
    for item in data:
        if not (
            isinstance(item, list)
            and len(item) == 2
            and isinstance(item[0], str)
            and isinstance(item[1], str)
        ):
            raise SystemExit(f"Invalid hardcoded frontend replacement entry in {path}: {item!r}")
        replacements.append((item[0], item[1]))
    return replacements


def is_plain_ui_text_replacement(source: str) -> bool:
    code_markers = ['"', "\\", "=", ";", "=>"]
    return "\n" not in source and not any(marker in source for marker in code_markers)


def is_structural_js_literal_context(text: str, literal_start: int) -> bool:
    prefix = text[max(0, literal_start - 160) : literal_start]
    if STRUCTURAL_JS_ALIAS_CONTEXT_RE.search(prefix) is not None:
        return True
    short_prefix = prefix[-96:] if len(prefix) > 96 else prefix
    return STRUCTURAL_JS_LITERAL_CONTEXT_RE.search(short_prefix) is not None


def is_quoted_property_key(text: str, start: int, end: int) -> bool:
    """判断带引号的命中是否是用作对象键或 switch 分支的标识。

    这类字符串是查表用的键（例如模型选择器把服务端英文标签映射到消息 id），
    替换成中文会让按英文键的查找失败、回退显示英文原文，也可能改变分支逻辑。
    """
    after = text[end : end + 8]
    if re.match(r"\s*:", after) is None:
        return False
    index = start - 1
    while index >= 0 and text[index] in " \t\r\n":
        index -= 1
    if index < 0:
        return True
    if text[index] in "{,":
        return True
    prefix = text[max(0, start - 16) : start]
    return re.search(r"\bcase\s*$", prefix) is not None


def is_quoted_lookup_operand(text: str, start: int, end: int) -> bool:
    """判断带引号的命中是否在查表/比较位置，而不是展示文案。

    形如 ``mapping["Software Engineer"]`` 的中括号取值、``x === "Untitled"``
    的相等比较，以及 ``case "Theme"`` 的分支标签，都是数据标识；替换后会和
    英文数据失配，可能让 ``formatMessage(undefined)`` 抛错或让分支失效。
    """
    before = text[:start]
    stripped = before.rstrip(" \t\r\n")
    if stripped.endswith("["):
        index = len(stripped) - 2
        while index >= 0 and stripped[index] in " \t\r\n":
            index -= 1
        if index >= 0 and (stripped[index].isalnum() or stripped[index] in "_$])'\"`."):
            return True
    tail = re.search(r"(===|!==|==|!=)\s*$", before)
    if tail is not None:
        return True
    return re.search(r"\bcase\s*$", before) is not None


_RELEASE_NOTES_ENTRY_RE = re.compile(
    r'surface:"[^"]{1,24}",kind:"(?:feat|fix|improvement)",text:'
)


def is_release_notes_bundle(text: str) -> bool:
    """判断 chunk 是否内嵌「更新日志」条目数据。

    条目正文是发布说明原文，不是界面文案；静态替换会在正文里逐词命中
    界面词表，产生中英混排的日志条目。界面标题仍由 i18n 词表提供译文。
    """
    return len(_RELEASE_NOTES_ENTRY_RE.findall(text)) >= 2


def replace_frontend_hardcoded_text(
    text: str,
    source: str,
    target: str,
    pattern: re.Pattern[str] | None = None,
) -> tuple[str, int]:
    if STRUCTURAL_JS_IDENTIFIER_RE.fullmatch(source) or source in STRUCTURAL_JS_LITERAL_REPLACEMENTS:
        return text, 0

    quoted = re.fullmatch(r"""(["'])([^"'\n]+)\1""", source)
    replacement_count = 0

    def guarded_replace(match: re.Match[str], replacement: str) -> str:
        nonlocal replacement_count
        if is_structural_js_literal_context(text, match.start()):
            return match.group(0)
        if is_quoted_property_key(text, match.start(), match.end()):
            return match.group(0)
        if is_quoted_lookup_operand(text, match.start(), match.end()):
            return match.group(0)
        if _is_translated_default_message(text, match.start(), match.end()):
            return match.group(0)
        if _is_translated_default_message_content(text, match.start(), match.end()):
            return match.group(0)
        replacement_count += 1
        return replacement

    if quoted is not None and quoted.group(2).strip():
        # 词表里带引号的条目用于精确匹配同引号的字面量（如 "Appearance"）；
        # 逐处命中同样要避开对象键和已有译文的 defaultMessage。
        quote, inner = quoted.group(1), quoted.group(2)
        if len(target) >= 2 and target[0] == target[-1] and target[0] in "\"'`":
            target_inner = target[1:-1]
        else:
            target_inner = target
        literal_pattern = re.compile(re.escape(quote) + re.escape(inner) + re.escape(quote))
        return (
            literal_pattern.sub(
                lambda match: guarded_replace(match, f"{quote}{target_inner}{quote}"),
                text,
            ),
            replacement_count,
        )

    default_message = re.fullmatch(
        r'defaultMessage:"((?:[^"\\]|\\.)*)"(?:,id:"([^"]+)")?', source
    )
    if default_message is not None:
        source_id = default_message.group(2)
        if source_id is not None:
            if source_id in _WORKER_TRANSLATED_MESSAGE_IDS:
                return text, 0
            count = text.count(source)
            if count:
                text = text.replace(source, target)
            return text, count
        compound_pattern = re.compile(re.escape(source))
        compound_count = 0

        def replace_compound(match: re.Match[str]) -> str:
            nonlocal compound_count
            after = text[match.end() : match.end() + 96]
            id_match = re.match(r'\s*,\s*id:"([^"]+)"', after)
            if id_match and id_match.group(1) in _WORKER_TRANSLATED_MESSAGE_IDS:
                return match.group(0)
            compound_count += 1
            return target

        return compound_pattern.sub(replace_compound, text), compound_count

    if not is_plain_ui_text_replacement(source):
        if source not in text:
            return text, 0
        literal_pattern = re.compile(re.escape(source))
        literal_count = 0

        def replace_literal(match: re.Match[str]) -> str:
            nonlocal literal_count
            if _is_translated_default_message_content(text, match.start(), match.end()):
                return match.group(0)
            literal_count += 1
            return target

        return literal_pattern.sub(replace_literal, text), literal_count

    if pattern is None:
        pattern = re.compile(r'(?P<quote>["\'`])' + re.escape(source) + r"(?P=quote)")

    def replace_match(match: re.Match[str]) -> str:
        quote = match.group("quote")
        return guarded_replace(match, f"{quote}{target}{quote}")

    return pattern.sub(replace_match, text), replacement_count


def _is_translated_default_message(text: str, start: int, end: int) -> bool:
    """跳过已有 i18n 译文的 defaultMessage，让运行时切换语言仍能还原英文。"""
    if not _WORKER_TRANSLATED_MESSAGE_IDS:
        return False
    before = text[max(0, start - 24) : start]
    if re.search(r"defaultMessage:\s*$", before) is None:
        return False
    after = text[end : end + 96]
    id_match = re.match(r'\s*,\s*id:"([^"]+)"', after)
    return bool(id_match and id_match.group(1) in _WORKER_TRANSLATED_MESSAGE_IDS)


def _default_message_id_at(text: str, position: int) -> str | None:
    """返回 *position* 所在 defaultMessage 字面量的消息 id（含长文中间片段）。"""
    marker = 'defaultMessage:"'
    index = text.rfind(marker, max(0, position - 200_000), position + 1)
    if index < 0:
        return None
    content_start = index + len(marker)
    if position < content_start:
        return None
    cursor = content_start
    while cursor < position:
        if text[cursor] == "\\":
            cursor += 2
            continue
        if text[cursor] == '"':
            return None
        cursor += 1
    cursor = position
    while cursor < len(text):
        char = text[cursor]
        if char == "\\":
            cursor += 2
            continue
        if char == '"':
            break
        cursor += 1
    if cursor >= len(text):
        return None
    after = text[cursor + 1 : cursor + 100]
    id_match = re.match(r'\s*,\s*id:"([^"]+)"', after)
    return id_match.group(1) if id_match else None


def _is_translated_default_message_content(text: str, start: int, end: int) -> bool:
    """长文档等按内容直接替换时，判断命中是否落在已有译文的 defaultMessage 内。"""
    if not _WORKER_TRANSLATED_MESSAGE_IDS:
        return False
    message_id = _default_message_id_at(text, start)
    return message_id is not None and message_id in _WORKER_TRANSLATED_MESSAGE_IDS


_WORKER_RULES: list[tuple[str, str, "re.Pattern[str] | None"]] = []
_WORKER_TRANSLATED_MESSAGE_IDS: set[str] = set()


def _prepare_hardcoded_rules(
    replacement_items: list[tuple[str, str]],
) -> list[tuple[str, str, "re.Pattern[str] | None"]]:
    return [
        (
            source,
            target,
            re.compile(r'(?P<quote>["\'`])' + re.escape(source) + r"(?P=quote)")
            if is_plain_ui_text_replacement(source)
            else None,
        )
        for source, target in replacement_items
        if not (
            STRUCTURAL_JS_IDENTIFIER_RE.fullmatch(source)
            or source in STRUCTURAL_JS_LITERAL_REPLACEMENTS
        )
    ]


def _init_patch_worker(
    replacement_items: list[tuple[str, str]],
    translated_message_ids: set[str] | None = None,
) -> None:
    global _WORKER_RULES, _WORKER_TRANSLATED_MESSAGE_IDS
    _WORKER_RULES = _prepare_hardcoded_rules(replacement_items)
    _WORKER_TRANSLATED_MESSAGE_IDS = translated_message_ids or set()


def _patch_frontend_file(path_str: str) -> tuple[bool, int]:
    path = Path(path_str)
    text = path.read_text(encoding="utf-8")
    # 更新日志条目正文保持原文，避免逐词替换成中英混排。
    if is_release_notes_bundle(text):
        return False, 0
    # 任何替换（引号包裹或直接替换）都要求原文至少出现一次，粗筛可跳过绝大多数无命中文件。
    if not any(source in text for source, _, _ in _WORKER_RULES):
        return False, 0
    patched = text
    count = 0
    for source, target, pattern in _WORKER_RULES:
        # 前一条规则可能生成下一条规则的原文，因此按当前文本粗筛。
        if pattern is not None and source not in patched:
            continue
        patched, occurrences = replace_frontend_hardcoded_text(patched, source, target, pattern)
        if occurrences:
            count += occurrences
    if patched != text:
        path.write_text(patched, encoding="utf-8")
        return True, count
    return False, 0


def patch_hardcoded_frontend_strings(app: Path, lang_code: str, install_dynamic: bool = True) -> None:
    start = time.perf_counter()
    assets_dir = find_frontend_assets_dir(app)
    if assets_dir is None:
        raise SystemExit(
            f"Cannot find frontend JS bundle under {app / 'Contents/Resources/ion-dist'}"
        )
    replacement_items = sorted(
        load_frontend_hardcoded_replacements(lang_code),
        key=lambda item: len(item[0]),
        reverse=True,
    )
    frontend_catalog = load_json(get_language_config(lang_code)["frontend_translation"])
    translated_message_ids = {
        key
        for key, value in frontend_catalog.items()
        if isinstance(value, str) and value.strip()
    }
    # dynamic / statsig 词表与前端主词表分开合并；其中的消息同样由 react-intl
    # 按语言包提供译文，不需要静态替换。
    resource_code = resource_language_code(lang_code)
    for catalog_name in ("dynamic", "statsig"):
        catalog_path = RESOURCES / f"{catalog_name}-{resource_code}.json"
        if catalog_path.exists():
            catalog = load_json(catalog_path)
            translated_message_ids.update(
                key
                for key, value in catalog.items()
                if isinstance(value, str) and value.strip()
            )
    js_files = sorted(assets_dir.glob("*.js"))
    total_files = len(js_files)

    log(
        "Scanning frontend JS for hardcoded strings: "
        f"{total_files} files, {len(replacement_items)} replacement rules"
    )

    patched_files = 0
    patched_strings = 0

    def report(index: int) -> None:
        if index % 50 == 0 or index == total_files:
            log(
                "  scanned "
                f"{index}/{total_files} JS files, "
                f"{patched_strings} replacements so far ({elapsed_since(start)})"
            )

    pool = None
    results = None
    workers = min(os.cpu_count() or 1, 12)
    if workers > 1 and total_files > 64:
        try:
            from concurrent.futures import ProcessPoolExecutor

            # 文件互相独立，可并行；大文件先派发以均衡各 worker 负载。
            # 子进程启动/任务提交可能因受限环境失败，整体回退单进程；
            # 而迭代结果阶段的工作异常仍会照常抛出终止安装。
            by_size = sorted(js_files, key=lambda p: p.stat().st_size, reverse=True)
            pool = ProcessPoolExecutor(
                max_workers=workers,
                initializer=_init_patch_worker,
                initargs=(replacement_items, translated_message_ids),
            )
            results = pool.map(_patch_frontend_file, (str(p) for p in by_size), chunksize=1)
        except Exception as exc:
            log(f"Parallel scan unavailable ({type(exc).__name__}: {exc}); falling back to single process")
            if pool is not None:
                pool.shutdown(wait=False, cancel_futures=True)
            pool = None
            results = None

    if pool is not None and results is not None:
        try:
            for index, (file_patched, count) in enumerate(results, start=1):
                patched_files += int(file_patched)
                patched_strings += count
                report(index)
        finally:
            pool.shutdown()
    else:
        _init_patch_worker(replacement_items, translated_message_ids)
        for index, path in enumerate(js_files, start=1):
            file_patched, count = _patch_frontend_file(str(path))
            patched_files += int(file_patched)
            patched_strings += count
            report(index)

    log(
        "Patched hardcoded frontend strings: "
        f"{patched_strings} replacements in {patched_files} files ({elapsed_since(start)})"
    )
    patch_frontend_runtime(assets_dir, lang_code, install_dynamic=install_dynamic)


DYNAMIC_UI_SCRIPT = r"""
;(function(){
if(typeof document==="undefined"||!document.documentElement)return;
var g=globalThis;
if(g.__claudeZhDynamicLayer)return;
g.__claudeZhDynamicLayer=1;
var L=__CLAUDE_ZH_WINDOW_LABEL__;
var M=__CLAUDE_ZH_DYNAMIC_MESSAGES__;
var R={},K;
for(K in M)if(Object.prototype.hasOwnProperty.call(M,K))R[M[K]]=K;
var EN=/(\d+(?:\.\d+)?\s*[KMG])\s+context window/i;
var ZH=/(\d+(?:\.\d+)?\s*[KMG])\s+(?:上下文窗口|上下文視窗)/;
var ML={};
var initialZh=null;
function isClaudeId(id){
  return /^claude-/i.test(id)||/^(?:honly-)?[a-z]+-v\d+/i.test(id);
}
function collectModelLabels(state){
  var b=state&&state.bootstrapBundle,cfg=b&&b.modelSelectorConfig;
  if(!Array.isArray(cfg))return false;
  var base={},i,j,models,m,id,name;
  for(i=0;i<cfg.length;i++){
    models=cfg[i]&&cfg[i].models;
    if(!Array.isArray(models))continue;
    for(j=0;j<models.length;j++){
      m=models[j];
      if(!m||typeof m.id!=="string"||typeof m.name!=="string")continue;
      id=m.id.replace(/\[1m\]$/i,"");
      name=m.name.trim();
      if(!id||!name||name===id||isClaudeId(id))continue;
      if(!has(base,id))base[id]=name;
    }
  }
  var next={},k,nk;
  for(k in base)if(has(base,k)){
    next[k]=base[k];
    nk=k+"[1m]";
    next[nk]=/1M$/.test(base[k])?base[k]:base[k]+" 1M";
  }
  ML=next;
  return true;
}
var mlBound=false;
function initModelLabels(){
  if(mlBound)return;
  try{
    var api=g["claude.settings"]&&g["claude.settings"].Custom3pSetup;
    var store=api&&api.bootstrapStateStore;
    if(!store)return;
    mlBound=true;
    var onUpdate=function(state){if(collectModelLabels(state)&&typeof rescan==="function")rescan()};
    if(store.onStateChange)try{store.onStateChange(onUpdate)}catch(e){}
    var hadSync=false;
    if(store.getStateSync)try{hadSync=collectModelLabels(store.getStateSync())}catch(e){}
    if(store.getState&&store.getState().then)store.getState().then(function(s){
      if(collectModelLabels(s)&&!hadSync&&typeof rescan==="function")rescan();
    },function(){});
  }catch(e){}
}
function isZh(){
  try{var s=localStorage.getItem("spa:locale");if(s)return /^zh/i.test(s)}catch(e){}
  var l=document.documentElement.lang;
  if(l)return /^zh/i.test(l);
  return initialZh===true;
}
function norm(t){return t.replace(/[\u2018\u2019]/g,"'").replace(/\u00a0/g," ")}
function has(o,k){return Object.prototype.hasOwnProperty.call(o,k)}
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
  if(has(ML,t)){r=ML[t];}
  else if(isZh()){
    if(t.toLowerCase().indexOf("context window")>=0&&EN.test(t)){r=t.replace(EN,"$1 "+L);}
    else{var k=norm(t);if(has(M,k))r=M[k];}
  }else{
    if((t.indexOf("上下文窗口")>=0||t.indexOf("上下文視窗")>=0)&&ZH.test(t)){r=t.replace(ZH,"$1 context window");}
    else if(has(R,t)){r=R[t];}
  }
  if(r===undefined||r===t)return;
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
function boot(){initModelLabels();rescan()}
if(api&&api.getInitialLocale){
  try{api.getInitialLocale().then(function(r){
    var l=r&&(r.locale||r.language);
    if(l)initialZh=/^zh/i.test(String(l));
    boot();
  },boot)}catch(e){boot()}
}else boot();
})();
"""

DYNAMIC_UI_MARKER = "g.__claudeZhDynamicLayer=1"
DYNAMIC_WINDOW_LABELS = {
    "zh-CN": "上下文窗口",
    "zh-TW": "上下文視窗",
    "zh-HK": "上下文視窗",
}


def dynamic_messages(lang_code: str, resources: Path | None = None) -> dict[str, str]:
    """运行时下发、无法静态替换的固定文案（如 CLI 通知正文）的三地映射。"""
    catalog = load_json((resources or RESOURCES) / "frontend-runtime-zh.json")
    messages = catalog.get(lang_code, {}).get("dynamicMessages", {})
    if not isinstance(messages, dict) or not all(
        isinstance(key, str) and key and isinstance(value, str) and value
        for key, value in messages.items()
    ):
        raise SystemExit(f"运行时动态文案词表格式不受支持: {lang_code}")
    return messages


def build_dynamic_payload(lang_code: str, resources: Path | None = None) -> str:
    label = DYNAMIC_WINDOW_LABELS.get(lang_code)
    if label is None:
        return ""
    encode = lambda value: json.dumps(value, ensure_ascii=False).replace(  # noqa: E731
        "\u2028", "\\u2028"
    ).replace("\u2029", "\\u2029")
    return DYNAMIC_UI_SCRIPT.replace(
        "__CLAUDE_ZH_WINDOW_LABEL__", json.dumps(label, ensure_ascii=False)
    ).replace(
        "__CLAUDE_ZH_DYNAMIC_MESSAGES__", encode(dynamic_messages(lang_code, resources))
    )


def install_dynamic_ui_layer_in_assets(
    assets_dir: Path, lang_code: str, resources: Path | None = None
) -> tuple[str, str, int]:
    """向前端 shared-0 chunk 注入运行时动态补译层。

    与 Linux/Windows 使用同一载荷；返回 (状态, chunk 名, 运行时文案条数)，
    状态为 injected / already / missing / unsupported。
    """
    label = DYNAMIC_WINDOW_LABELS.get(lang_code)
    if label is None:
        return ("unsupported", "", 0)
    messages = dynamic_messages(lang_code, resources)
    count = len(messages)
    candidates = sorted(assets_dir.glob("shared-0-*.js"))
    if not candidates:
        return ("missing", "", count)
    path = candidates[0]
    text = path.read_text(encoding="utf-8")
    if DYNAMIC_UI_MARKER in text:
        return ("already", path.name, count)
    payload = build_dynamic_payload(lang_code, resources)
    path.write_text(text.rstrip() + "\n" + payload, encoding="utf-8")
    return ("injected", path.name, count)


FRONTEND_RUNTIME_FILE = "claude-zh-runtime.js"
FRONTEND_RUNTIME_MARKER = "// Claude Desktop localization runtime"
FRONTEND_RUNTIME_IMPORT = f'from "./{FRONTEND_RUNTIME_FILE}"'


def compile_frontend_locale_pattern(pattern: str) -> re.Pattern[str]:
    """Read the capture names and backreferences shared with the Windows patcher."""
    pattern = pattern.replace("<id>", r"[$A-Za-z_][$0-9A-Za-z_]*")
    pattern = re.sub(r"\(\?<([A-Za-z]\w*)>", r"(?P<\1>", pattern)
    pattern = re.sub(r"\\k<([A-Za-z]\w*)>", r"(?P=\1)", pattern)
    return re.compile(pattern, re.ASCII)


def frontend_locale_hooks(bundles: dict[str, str], specs: list[dict]) -> list[tuple[str, str, str]]:
    # The main window and isolated frame use different Intl contexts.
    hooks = []
    for spec in specs:
        regex = compile_frontend_locale_pattern(spec["pattern"])
        candidates = []
        for name, text in bundles.items():
            if spec["anchor"] not in text:
                continue
            hits = list(regex.finditer(text))
            if len(hits) != 1:
                continue
            symbol = hits[0]["hook"]
            exports = ",".join(re.findall(r"\bexport\s*\{([^{}]+)\}", text))
            exported = re.findall(r"(?:^|,)\s*" + re.escape(symbol) + r"(?:\s+as\s+([\w$]+))?\s*(?=,|$)", exports)
            if len(exported) == 1:
                candidates.append((name, exported[0] or symbol, spec["locale"]))
        if len(candidates) == 1:
            hooks.append(candidates[0])
    return hooks


def frontend_locale_overlays(bundles: dict[str, str], profile: dict, lang_code: str) -> dict[str, str]:
    runtime_template = (ROOT / "scripts" / "frontend-locale-runtime.js").read_text(encoding="utf-8")
    texts = load_json(RESOURCES / "frontend-runtime-zh.json")[lang_code]
    aliases = [lang_code.lower(), "zh-hant" if lang_code != "zh-CN" else "zh-hans"]
    if lang_code == "zh-CN":
        aliases.append("zh")
    runtime = runtime_template.replace("__CLAUDE_ZH_TEXT__", json.dumps({**texts, "aliases": aliases}))
    if FRONTEND_RUNTIME_FILE in bundles and not bundles[FRONTEND_RUNTIME_FILE].startswith(FRONTEND_RUNTIME_MARKER):
        log(f"Dynamic frontend localization skipped: {FRONTEND_RUNTIME_FILE} already exists")
        return {}

    hooks = frontend_locale_hooks(bundles, profile["hooks"])
    rules = [(rule, compile_frontend_locale_pattern(rule["pattern"])) for rule in profile["rules"]]
    exported_helpers = re.findall(r"^export function (\w+)\(", runtime_template, re.MULTILINE)
    overlays = {}
    for name, original in bundles.items():
        if name == FRONTEND_RUNTIME_FILE or FRONTEND_RUNTIME_IMPORT in original or is_release_notes_bundle(original):
            continue
        imports = set(re.findall(r'''\}\s*from\s*["']\./([\w.-]+\.js)["']''', original))
        hook = next((entry for entry in hooks if entry[0] in imports), None)
        text = original
        replacements = []
        needs_hook = False
        for rule, regex in rules:
            if rule["anchor"] not in text or (rule["hook"] and hook is None):
                continue
            hits = list(regex.finditer(text))
            if len(hits) != 1:
                continue
            match = hits[0]
            replacement = re.sub(r"@@(\w+)@@", lambda token: match[token[1]], rule["replacement"])
            text = text[:match.start()] + replacement + text[match.end():]
            replacements.append(rule["replacement"])
            needs_hook |= rule["hook"]
        if not replacements:
            continue
        prelude = ""
        if needs_hook:
            module, symbol, locale = hook
            prelude += f'import {{{symbol} as claudeZhUpstreamLocale}} from "./{module}";\n'
            prelude += (
                f"function claudeZhReadLocale(){{return claudeZhUpstreamLocale(){locale}"
                "??globalThis.document?.documentElement.lang;}\n"
            )
        if any("claudeZhGatewayLabel" in r for r in replacements):
            prelude += 'function claudeZhGatewayLabel(){return claudeZhProviderName(claudeZhReadLocale(),"gateway");}\n'
        used = prelude + "".join(replacements)
        helpers = ",".join(helper for helper in exported_helpers if helper + "(" in used)
        overlays[name] = f'import {{{helpers}}} {FRONTEND_RUNTIME_IMPORT};\n' + prelude + text

    if (overlays or any(FRONTEND_RUNTIME_IMPORT in text for text in bundles.values())) and bundles.get(FRONTEND_RUNTIME_FILE) != runtime:
        overlays[FRONTEND_RUNTIME_FILE] = runtime
    return overlays


def patch_frontend_runtime(assets_dir: Path, lang_code: str, install_dynamic: bool = True) -> None:
    profile = load_json(ROOT / "scripts" / "frontend-locale-patches.json")
    anchors = tuple(spec["anchor"] for spec in profile["hooks"] + profile["rules"]) + (FRONTEND_RUNTIME_IMPORT,)
    bundles = {}
    for path in assets_dir.glob("*.js"):
        text = path.read_text(encoding="utf-8")
        if path.name == FRONTEND_RUNTIME_FILE or any(anchor in text for anchor in anchors):
            bundles[path.name] = text
    overlays = frontend_locale_overlays(bundles, profile, resource_language_code(lang_code))
    for name, text in overlays.items():
        (assets_dir / name).write_text(text, encoding="utf-8")
    log(f"Dynamic frontend localization: {len(overlays)} JS files updated")
    if not install_dynamic:
        return
    status, chunk, count = install_dynamic_ui_layer_in_assets(assets_dir, lang_code)
    if status == "injected":
        log(
            f"Injected runtime dynamic localization layer: {chunk} "
            f"({count} runtime messages)"
        )
    elif status == "already":
        log(f"Runtime dynamic localization layer already installed: {chunk}")


def load_slash_command_gloss_config(lang_code: str) -> tuple[dict[str, Any], dict[str, str]]:
    profile = load_json(RESOURCES / "slash-command-menu-patch.json")
    labels = load_json(RESOURCES / "slash-command-glosses.json")[lang_code]
    if not isinstance(labels, dict) or not labels or any(
        not re.fullmatch(r"[a-z][a-z0-9-]*", key)
        or not isinstance(value, str) or not value.strip()
        for key, value in labels.items()
    ):
        raise ValueError("Invalid slash command gloss catalog")
    return profile, labels


def _slash_gloss_replacement(match: re.Match[str], profile: dict[str, Any], patched: bool = False) -> str:
    original = match.group(0).split(":", 1)[1].lstrip()
    if patched:
        original = original[1:]
    values = {"__ORIGINAL__": original, "__ITEM__": match.group(3), "__JSX__": match.group(1)}
    return re.sub(r"__ORIGINAL__|__ITEM__|__JSX__", lambda token: values[token.group(0)], profile["replacement"])


def replace_slash_command_menu_text(
    text: str, profile: dict[str, Any], labels: dict[str, str]
) -> tuple[str, str]:
    """只修改真实菜单行的显示层，不修改 label、命令 ID、搜索和点击回调。"""
    if not re.search(profile["module_pattern"], text):
        raise ValueError("SlashCommandMenuPopupBody export not found")
    marker = profile["marker"]
    encoded = json.dumps(labels, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    encoded = encoded.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    suffix = "\n" + marker + profile["suffix"].replace("__LABELS__", encoded)
    if marker in text:
        if text.count(marker) != 1 or "\n" + marker not in text:
            raise ValueError("Ambiguous slash command gloss marker")
        body, tail = text.split("\n" + marker, 1)
        left, right = profile["suffix"].split("__LABELS__", 1)
        if not tail.startswith(left) or not tail.endswith(right):
            raise ValueError("Unrecognized existing slash command helper")
        try:
            previous_labels = json.loads(tail[len(left):len(tail) - len(right)])
        except json.JSONDecodeError as exc:
            raise ValueError("Invalid existing slash command catalog") from exc
        pattern = profile["anchor_pattern"].replace("children:", r"children:\[", 1)
        matches = list(re.finditer(pattern, body))
        if len(matches) != 1:
            raise ValueError("Existing slash menu row is missing or ambiguous")
        replacement = _slash_gloss_replacement(matches[0], profile, patched=True)
        start = matches[0].start()
        if body[start:start + len(replacement)] != replacement:
            raise ValueError("Existing slash menu row does not match the patch")
        if previous_labels == labels:
            return text, "already"
        return body + suffix, "updated"

    if "__claudeZhSlashGloss" in text or "__claudeZhSlashLabels" in text:
        raise ValueError("Slash command helper name already exists")
    matches = list(re.finditer(profile["anchor_pattern"], text))
    if len(matches) != 1:
        raise ValueError("Expected exactly one slash menu label anchor")
    match = matches[0]
    if not re.search(re.escape(match.group(3)) + r'\.type\s*===\s*"skill"', text):
        raise ValueError("Slash menu skill row not found")
    updated = text[:match.start()] + _slash_gloss_replacement(match, profile) + text[match.end():]
    return updated + suffix, "updated"


def patch_slash_command_menu(app: Path, lang_code: str) -> int:
    assets_dir = find_frontend_assets_dir(app)
    if assets_dir is None:
        log("WARNING: Slash command gloss skipped: frontend assets not found")
        return 0
    profile, labels = load_slash_command_gloss_config(lang_code)
    candidates = []
    for path in sorted(assets_dir.glob("*.js")):
        text = path.read_text(encoding="utf-8")
        if re.search(profile["module_pattern"], text):
            candidates.append((path, text))
    if len(candidates) != 1:
        log("WARNING: Slash command gloss skipped: expected one menu component")
        return 0
    path, text = candidates[0]
    try:
        updated, status = replace_slash_command_menu_text(text, profile, labels)
    except ValueError as exc:
        log(f"WARNING: Slash command gloss skipped: {exc}")
        return 0
    if status == "already":
        log(f"Slash command gloss already installed: {path.name}")
        return 0
    path.write_text(updated, encoding="utf-8")
    log(f"Patched bilingual slash command menu ({lang_code}): {path.name}")
    return 1


def align4(value: int) -> int:
    return value + ((4 - (value % 4)) % 4)


def read_asar_header(data: bytes, path: Path) -> tuple[int, str, dict[str, Any]]:
    if len(data) < 16:
        raise SystemExit(f"Unsupported app.asar header in {path}")

    size_pickle_payload = struct.unpack_from("<I", data, 0)[0]
    header_size = struct.unpack_from("<I", data, 4)[0]
    if size_pickle_payload != 4 or header_size <= 0 or len(data) < 8 + header_size:
        raise SystemExit(f"Unsupported app.asar size pickle in {path}")

    header_pickle = data[8 : 8 + header_size]
    header_payload_size = struct.unpack_from("<I", header_pickle, 0)[0]
    header_string_size = struct.unpack_from("<i", header_pickle, 4)[0]
    expected_payload_size = align4(4 + header_string_size)
    if header_payload_size != expected_payload_size or header_size != 4 + header_payload_size:
        raise SystemExit(f"Unsupported app.asar header pickle in {path}")

    header_start = 8
    header_end = header_start + header_string_size
    header_string = header_pickle[header_start:header_end].decode("utf-8")
    header = json.loads(header_string)
    if not isinstance(header, dict):
        raise SystemExit(f"Unsupported app.asar header JSON in {path}")
    return header_size, header_string, header


def walk_asar_entries(header: dict[str, Any]):
    """Yield (relative_path, entry) for every file entry in an ASAR header."""
    stack: list[tuple[str, dict[str, Any]]] = [("", header)]
    while stack:
        prefix, node = stack.pop()
        files = node.get("files") if isinstance(node, dict) else None
        if not isinstance(files, dict):
            continue
        for name, child in files.items():
            if not isinstance(child, dict):
                continue
            relative = f"{prefix}/{name}" if prefix else name
            if "files" in child:
                stack.append((relative, child))
            else:
                yield relative, child


def asar_entry(header: dict[str, Any], relative: str) -> dict[str, Any] | None:
    node: Any = header
    for part in relative.split("/"):
        files = node.get("files") if isinstance(node, dict) else None
        if not isinstance(files, dict) or part not in files:
            return None
        node = files[part]
    if not isinstance(node, dict) or "files" in node:
        return None
    return node


def read_asar_entry(data: bytes, header_size: int, header: dict[str, Any], relative: str) -> bytes | None:
    """Read one file entry from an in-memory ASAR archive."""
    entry = asar_entry(header, relative)
    if entry is None or entry.get("unpacked"):
        return None
    offset = int(entry["offset"])
    size = int(entry["size"])
    start = 8 + header_size + offset
    if offset < 0 or size < 0 or start + size > len(data):
        raise SystemExit(f"ASAR 文件边界无效: {relative}")
    return data[start : start + size]


def asar_header_hash(header_string: str) -> str:
    return hashlib.sha256(header_string.encode("utf-8")).hexdigest()


def asar_content_integrity(data: bytes) -> dict[str, Any]:
    blocks = [
        hashlib.sha256(data[offset : offset + ASAR_INTEGRITY_BLOCK_SIZE]).hexdigest()
        for offset in range(0, len(data), ASAR_INTEGRITY_BLOCK_SIZE)
    ]
    if not blocks:
        blocks = [hashlib.sha256(b"").hexdigest()]
    return {
        "algorithm": "SHA256",
        "hash": hashlib.sha256(data).hexdigest(),
        "blockSize": ASAR_INTEGRITY_BLOCK_SIZE,
        "blocks": blocks,
    }


def extract_asar(asar_path: Path, destination: Path, unpacked: set[str] | None = None) -> None:
    """Expand an ASAR archive into *destination*.

    Files flagged ``unpacked`` are copied from the sibling ``.unpacked`` directory;
    their relative paths are recorded in *unpacked* so repacking can preserve them.
    """
    data = asar_path.read_bytes()
    header_size, _header_string, header = read_asar_header(data, asar_path)
    data_start = 8 + header_size
    unpacked_root = Path(str(asar_path) + ".unpacked")
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve()

    for relative, entry in walk_asar_entries(header):
        parts = relative.split("/")
        if any(part in ("", ".", "..") or "\\" in part for part in parts):
            raise SystemExit(f"ASAR 包含不安全路径: {relative}")
        target = (destination / Path(*parts)).resolve()
        if target != root and root not in target.parents:
            raise SystemExit(f"ASAR 路径越界: {relative}")
        if entry.get("link"):
            raise SystemExit(f"暂不支持包含软链接的 ASAR: {relative}")

        target.parent.mkdir(parents=True, exist_ok=True)
        if entry.get("unpacked"):
            source = unpacked_root / Path(*parts)
            if not source.is_file():
                raise SystemExit(f"ASAR unpacked 文件缺失: {relative}")
            shutil.copy2(source, target)
            if unpacked is not None:
                unpacked.add(relative)
            continue

        offset = int(entry["offset"])
        size = int(entry["size"])
        if offset < 0 or size < 0 or data_start + offset + size > len(data):
            raise SystemExit(f"ASAR 文件边界无效: {relative}")
        target.write_bytes(data[data_start + offset : data_start + offset + size])


def encode_asar_header(header: dict[str, Any]) -> bytes:
    header_bytes = json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    payload_size = align4(4 + len(header_bytes))
    return (
        struct.pack("<IIII", 4, 4 + payload_size, payload_size, len(header_bytes))
        + header_bytes
        + b"\x00" * (payload_size - 4 - len(header_bytes))
    )


def build_asar(source_dir: Path, destination: Path, unpacked: set[str] | None = None) -> None:
    """Pack *source_dir* into an Electron-compatible ASAR archive."""
    unpacked = unpacked or set()
    file_entries: list[tuple[Path, str, dict[str, Any]]] = []

    def walk(directory: Path, node: dict[str, Any]) -> None:
        for item in sorted(directory.iterdir(), key=lambda path: path.name):
            if item.is_symlink():
                raise SystemExit(f"ASAR 源目录包含不支持的软链接: {item}")
            if item.is_dir():
                child: dict[str, Any] = {"files": {}}
                node["files"][item.name] = child
                walk(item, child)
            elif item.is_file():
                relative = str(item.relative_to(source_dir)).replace(os.sep, "/")
                entry: dict[str, Any] = {"size": item.stat().st_size}
                node["files"][item.name] = entry
                file_entries.append((item, relative, entry))
            else:
                raise SystemExit(f"ASAR 源目录包含不支持的文件类型: {item}")

    header: dict[str, Any] = {"files": {}}
    walk(source_dir, header)

    offset = 0
    for path, relative, entry in file_entries:
        entry["offset"] = str(offset)
        entry["integrity"] = asar_content_integrity(path.read_bytes())
        if relative in unpacked:
            # unpacked 文件不写入归档数据区，Electron 从同名 .unpacked 目录读取。
            entry["unpacked"] = True
            continue
        offset += int(entry["size"])

    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(destination.name + ".tmp")
    unpacked_root = Path(str(destination) + ".unpacked")
    try:
        with temporary.open("wb") as output:
            output.write(encode_asar_header(header))
            for path, relative, _entry in file_entries:
                if relative in unpacked:
                    continue
                with path.open("rb") as source:
                    shutil.copyfileobj(source, output)
        os.replace(temporary, destination)
    finally:
        temporary.unlink(missing_ok=True)

    if unpacked:
        unpacked_root.mkdir(parents=True, exist_ok=True)
        for relative in sorted(unpacked):
            source = source_dir / Path(*relative.split("/"))
            target = unpacked_root / Path(*relative.split("/"))
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)


def get_frontend_bundle_mode(app: Path) -> str:
    if (app / FRONTEND_ASAR_REL).is_file():
        return "asar"
    if (app / FRONTEND_DIR_REL).is_dir():
        return "directory"
    return "missing"


def prepare_frontend_target(app: Path) -> dict[str, Any]:
    """Expose the frontend bundle as a directory so the existing patches work unchanged.

    Claude 4.29+ ships ``ion-dist.asar``; it is expanded into a temporary
    ``ion-dist`` directory inside the patched app copy and repacked in
    :func:`finalize_frontend_target`.
    """
    mode = get_frontend_bundle_mode(app)
    asar = app / FRONTEND_ASAR_REL
    directory = app / FRONTEND_DIR_REL
    if mode == "asar":
        if directory.exists():
            # Claude 4.16336 起同时保留 ion-dist.asar 与一个只含占位页的 ion-dist 目录
            # （占位页提示旧版本已被覆盖，当前版本不会加载）。目录内没有 JS 时按占位页
            # 处理，删除后继续使用 ASAR 布局。
            if any(directory.rglob("*.js")):
                raise SystemExit(f"前端目录与 ASAR 同时存在，无法安全判定布局: {directory}")
            shutil.rmtree(directory)
            print(f"Removed placeholder frontend directory: {directory}")
        unpacked: set[str] = set()
        extract_asar(asar, directory, unpacked)
        print(f"Extracted ion-dist.asar for patching ({len(unpacked)} unpacked file(s))")
        return {"mode": "asar", "work": directory, "asar": asar, "unpacked": unpacked}
    if mode == "directory":
        return {"mode": "directory", "work": directory, "asar": None, "unpacked": set()}
    raise SystemExit(f"未找到前端资源: {directory} 或 {asar}")


def finalize_frontend_target(app: Path, target: dict[str, Any]) -> None:
    if target.get("mode") != "asar":
        return
    work: Path = target["work"]
    asar: Path = target["asar"]
    if not work.is_dir():
        raise SystemExit(f"ASAR 临时工作目录不存在: {work}")

    temporary = asar.with_name(asar.name + ".zh-cn-new")
    print("Rebuilding ion-dist.asar...")
    build_asar(work, temporary, target.get("unpacked") or set())
    try:
        data = temporary.read_bytes()
        _header_size, _header_string, header = read_asar_header(data, temporary)
        paths = {relative for relative, _entry in walk_asar_entries(header)}
        # Claude Desktop 19.56994+ 不再随包附带 i18n/en-US.json（英文即源文案，
        # 包内只发布已翻译语种的词表），只要存在任意一份 i18n 词表即可确认是前端包。
        has_i18n = any(
            path.startswith("i18n/") and path.endswith(".json") for path in paths
        )
        has_bundle = any(re.search(r"(^|/)assets/(?:[^/]+/)?index-[^/]+\.js$", path) for path in paths)
        if not (has_i18n and has_bundle):
            raise SystemExit("重新打包后的 ion-dist.asar 未通过结构校验。")
        os.replace(temporary, asar)
    finally:
        temporary.unlink(missing_ok=True)

    cleanup_frontend_target(target)
    update_electron_asar_integrity(app, "Resources/ion-dist.asar", asar)
    print("Rebuilt ion-dist.asar")


def cleanup_frontend_target(target: dict[str, Any] | None) -> None:
    if not target or target.get("mode") != "asar":
        return
    work = target.get("work")
    if isinstance(work, Path) and work.exists():
        shutil.rmtree(work, ignore_errors=True)


def compute_integrity_dictionary_digest(integrity: dict[str, Any]) -> str:
    """Digest Electron's package-time integrity dictionary (sorted key + algorithm + hash)."""
    hasher = hashlib.sha256()
    for key in sorted(integrity):
        entry = integrity[key]
        hasher.update(key.encode("utf-8"))
        hasher.update(str(entry.get("algorithm", "")).encode("utf-8"))
        hasher.update(str(entry.get("hash", "")).encode("utf-8"))
    return hasher.hexdigest()


def sync_integrity_digest_slot(app: Path, integrity: dict[str, Any]) -> int:
    """Update the package-time dictionary digest slot inside Electron Framework.

    Returns the number of patched slots (one per Mach-O slice). Older Electron
    builds have no slot; those are left untouched.
    """
    framework = app / ELECTRON_FRAMEWORK_REL
    if not framework.is_file():
        return 0
    data = bytearray(framework.read_bytes())
    digest = bytes.fromhex(compute_integrity_dictionary_digest(integrity))
    updated = 0
    start = 0
    while True:
        index = data.find(INTEGRITY_DIGEST_SENTINEL, start)
        if index < 0:
            break
        slot = index + len(INTEGRITY_DIGEST_SENTINEL)
        if slot + 34 > len(data):
            break
        # used=0 表示打包时未启用字典摘要，保持 fail-open。
        if data[slot] == 1:
            data[slot] = 1
            data[slot + 1] = 1
            data[slot + 2 : slot + 34] = digest
            updated += 1
        start = index + 1
    if updated:
        framework.write_bytes(data)
    return updated


def verify_integrity_digest_slot(app: Path, integrity: dict[str, Any]) -> None:
    framework = app / ELECTRON_FRAMEWORK_REL
    if not framework.is_file():
        return
    data = framework.read_bytes()
    expected = compute_integrity_dictionary_digest(integrity)
    start = 0
    checked = 0
    while True:
        index = data.find(INTEGRITY_DIGEST_SENTINEL, start)
        if index < 0:
            break
        slot = index + len(INTEGRITY_DIGEST_SENTINEL)
        if slot + 34 > len(data):
            break
        if data[slot] == 1:
            actual = data[slot + 2 : slot + 34].hex()
            if actual != expected:
                raise SystemExit(
                    "Electron integrity dictionary digest mismatch in Electron Framework: "
                    f"binary has {actual!r}, expected {expected}."
                )
            checked += 1
        start = index + 1
    if checked:
        print(f"Verified Electron integrity dictionary digest ({checked} slice(s))")


def update_electron_asar_integrity(app: Path, key: str, asar_path: Path) -> bool:
    """Sync Info.plist ElectronAsarIntegrity for *key* when the app declares it."""
    info_plist = app / "Contents/Info.plist"
    with info_plist.open("rb") as f:
        info = plistlib.load(f)
    integrity = info.get("ElectronAsarIntegrity")
    if not isinstance(integrity, dict) or key not in integrity:
        return False
    data = asar_path.read_bytes()
    _header_size, header_string, _header = read_asar_header(data, asar_path)
    expected = asar_header_hash(header_string)
    if integrity[key].get("hash") == expected:
        return False
    integrity[key]["hash"] = expected
    with info_plist.open("wb") as f:
        plistlib.dump(info, f, fmt=plistlib.FMT_BINARY, sort_keys=False)
    sync_integrity_digest_slot(app, integrity)
    return True












































































def merge_frontend_locale(
    app: Path, lang_code: str, runtime_locale: str | None = None
) -> tuple[int, int, int]:
    target_locale = runtime_locale or lang_code
    config = get_language_config(lang_code)
    source = app / FRONTEND_I18N_REL / "en-US.json"
    target = app / FRONTEND_I18N_REL / f"{target_locale}.json"
    require_file(config["frontend_translation"])

    zh_pack = load_json(config["frontend_translation"])
    if not isinstance(zh_pack, dict):
        raise SystemExit("Unsupported frontend i18n JSON shape.")

    if source.is_file():
        en = load_json(source)
        if not isinstance(en, dict):
            raise SystemExit("Unsupported frontend i18n JSON shape.")
        merged: dict[str, Any] = {}
        translated = 0
        fallback = 0
        for key, value in en.items():
            if key in zh_pack:
                merged[key] = zh_pack[key]
                if zh_pack[key] != value:
                    translated += 1
            else:
                merged[key] = value
                fallback += 1
        extra = len(set(zh_pack) - set(en))
    else:
        # Claude Desktop 19.56994+ 不再随包附带 i18n/en-US.json：英文就是源码文案，
        # 包内只发布已翻译语种的词表。此时直接把项目词表作为目标语种词表写入。
        merged = {
            key: value for key, value in zh_pack.items() if isinstance(value, str) and value.strip()
        }
        translated = len(merged)
        fallback = 0
        extra = 0

    # 部分消息只以 defaultMessage 出现在 JS bundle 中，en-US 词表里没有对应 id。
    # 它们无法通过上面的按键合并进入词表，需要在合并后单独注入当前语言词表。
    js_only_path = RESOURCES / f"frontend-js-{resource_language_code(lang_code)}.json"
    js_only = load_json(js_only_path) if js_only_path.exists() else {}
    js_added = 0
    if isinstance(js_only, dict):
        for key, value in js_only.items():
            if isinstance(value, str) and value.strip():
                merged[key] = value
                js_added += 1
    if js_added:
        print(f"Injected {js_added} JS-only frontend messages into {target_locale}")

    save_json(target, merged)
    print(f"Installed frontend {target_locale}: {translated} translated, {fallback} fallback, {extra} extra old keys ignored")
    return translated, fallback, extra


def install_desktop_locale(
    app: Path, lang_code: str, runtime_locale: str | None = None
) -> None:
    target_locale = runtime_locale or lang_code
    config = get_language_config(lang_code)
    resources_dir = app / DESKTOP_RESOURCES_REL
    require_file(config["desktop_translation"])
    require_file(config["localizable_strings"])

    desktop_target = resources_dir / f"{target_locale}.json"
    shutil.copy2(config["desktop_translation"], desktop_target)
    # 独立窗口（如第三方推理配置）由前端 chunk 渲染，但文案取自壳层词表；
    # 这些条目沿用前端消息 id，壳层 en-US 词表里没有对应键，这里直接并入桌面词库。
    extra_path = RESOURCES / f"desktop-extra-{resource_language_code(lang_code)}.json"
    if extra_path.exists():
        merged = load_json(desktop_target)
        extra = load_json(extra_path)
        additions = {
            key: value
            for key, value in extra.items()
            if not merged.get(key) and isinstance(value, str) and value.strip()
        }
        if additions:
            merged.update(additions)
            save_json(desktop_target, merged)
            print(f"Injected {len(additions)} window strings into desktop shell {target_locale}")
    for folder in [f"{lang_code}.lproj", f"{lang_code.replace('-', '_')}.lproj"]:
        out_dir = resources_dir / folder
        out_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(config["localizable_strings"], out_dir / "Localizable.strings")
    print(f"Installed desktop shell {target_locale} resources")


def patch_desktop_shell_asar(app: Path, lang_code: str, runtime_locale: str) -> bool:
    """Supplement app.asar's native zh-Hans/zh-Hant shell catalog when present."""
    app_asar = app / APP_ASAR_REL
    if not app_asar.is_file():
        return False
    data = app_asar.read_bytes()
    header_size, _header_string, header = read_asar_header(data, app_asar)
    base_entry = "resources/i18n/en-US.json"
    locale_entry = f"resources/i18n/{runtime_locale}.json"
    base_content = read_asar_entry(data, header_size, header, base_entry)
    locale_content = read_asar_entry(data, header_size, header, locale_entry)
    if base_content is None or locale_content is None:
        return False

    base = json.loads(base_content)
    native = json.loads(locale_content)
    resource_code = resource_language_code(lang_code)
    overlay_path = RESOURCES / f"desktop-{resource_code}.json"
    overlay = load_json(overlay_path) if overlay_path.exists() else {}
    extra_path = RESOURCES / f"desktop-extra-{resource_code}.json"
    extra = load_json(extra_path) if extra_path.exists() else {}
    if not all(isinstance(catalog, dict) for catalog in (base, native, overlay, extra)):
        raise SystemExit(f"Unsupported desktop shell catalog JSON shape in {app_asar}")

    def needs_overlay(catalog: dict, key: str, value: object, base_value: object) -> bool:
        if not isinstance(value, str) or not value.strip() or value == base_value:
            return False
        current = catalog.get(key)
        if not current:
            return True
        # 新版官方语言包会把部分条目保留为与 en-US 相同的英文占位值，
        # 这类占位不能挡住项目 overlay 的中文译文；真实官方中文仍保留。
        return base_value is not None and current == base_value

    additions = {
        key: value
        for key, value in overlay.items()
        if key in base and needs_overlay(native, key, value, base[key])
    }
    extras = {
        key: value
        for key, value in extra.items()
        if needs_overlay(native, key, value, base.get(key))
    }
    if not additions and not extras:
        print(f"Desktop shell app.asar {runtime_locale} catalog already complete")
        return False

    content = json.dumps(native | additions | extras, ensure_ascii=False, indent=2).encode("utf-8")
    payload_start = 8 + header_size
    entry = asar_entry(header, locale_entry)
    assert entry is not None
    entry.update(
        size=len(content),
        offset=str(len(data) - payload_start),
        integrity=asar_content_integrity(content),
    )
    temporary = app_asar.with_name(app_asar.name + ".zh-cn-new")
    try:
        with temporary.open("wb") as output:
            output.write(encode_asar_header(header))
            output.write(memoryview(data)[payload_start:])
            output.write(content)
        os.replace(temporary, app_asar)
    finally:
        temporary.unlink(missing_ok=True)
    update_electron_asar_integrity(app, "Resources/app.asar", app_asar)
    print(
        f"Patched desktop shell app.asar {runtime_locale}: "
        f"+{len(additions)} shell, +{len(extras)} window strings"
    )
    return True


def install_statsig_locale(
    app: Path, lang_code: str, runtime_locale: str | None = None
) -> None:
    target_locale = runtime_locale or lang_code
    config = get_language_config(lang_code)
    statsig_dir = app / FRONTEND_I18N_REL / "statsig"
    if not statsig_dir.exists():
        return
    target = statsig_dir / f"{target_locale}.json"
    bundled = config["statsig_translation"]
    if bundled.exists():
        shutil.copy2(bundled, target)
    elif (statsig_dir / "en-US.json").exists():
        shutil.copy2(statsig_dir / "en-US.json", target)
    print(f"Installed statsig {target_locale} resource")


def install_dynamic_locale(
    app: Path, lang_code: str, runtime_locale: str | None = None
) -> None:
    target_locale = runtime_locale or lang_code
    dynamic_dir = app / FRONTEND_I18N_REL / "dynamic"
    source = dynamic_dir / "en-US.json"
    if not source.exists():
        # Claude < 2.9939.2 没有 dynamic 目录，无需处理。
        return
    # 2.9939.2 起 dynamic catalog 与主语言包一起强制加载（fetch 非 2xx 直接抛错），
    # 缺失会让整个 zh 语言包加载失败并回退英文。有随包中文 dynamic 词表时优先使用，
    # 否则按官方 en-US 原文兜底，保证加载不失败。
    localized = RESOURCES / f"dynamic-{resource_language_code(lang_code)}.json"
    shutil.copy2(localized if localized.exists() else source, dynamic_dir / f"{target_locale}.json")
    print(f"Installed frontend dynamic {target_locale} resource")


def app_bundle_identifier(app: Path) -> str | None:
    """Return CFBundleIdentifier of *app*, or None when it cannot be read."""
    info_plist = app / "Contents/Info.plist"
    try:
        with info_plist.open("rb") as f:
            plist = plistlib.load(f)
        value = plist.get("CFBundleIdentifier")
        return value if isinstance(value, str) and value else None
    except Exception:
        return None


ADHOC_RESTRICTED_ENTITLEMENT_KEYS = frozenset(
    {
        "application-identifier",
        "aps-environment",
        "beta-reports-active",
        "com.apple.application-identifier",
        "inter-app-audio",
        "keychain-access-groups",
    }
)
ADHOC_RESTRICTED_ENTITLEMENT_PREFIXES = ("com.apple.developer.", "com.apple.private.")


def load_provisioning_profile_entitlement_keys(app: Path) -> frozenset[str]:
    """Return entitlement keys declared in *app*'s embedded provisioning profile."""
    profile_path = app / "Contents/embedded.provisionprofile"
    if not profile_path.is_file():
        return frozenset()

    data: Any = None
    try:
        raw = profile_path.read_bytes()
        start = raw.find(b"<?xml")
        if start == -1:
            start = raw.find(b"<plist")
        end = raw.find(b"</plist>", start) if start != -1 else -1
        if start != -1 and end != -1:
            data = plistlib.loads(raw[start : end + len(b"</plist>")])
    except Exception:
        data = None

    if not isinstance(data, dict):
        result = subprocess.run(
            ["security", "cms", "-D", "-i", str(profile_path)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        if result.returncode == 0 and result.stdout.strip():
            try:
                data = plistlib.loads(result.stdout)
            except Exception:
                data = None

    if not isinstance(data, dict):
        return frozenset()
    entitlements = data.get("Entitlements")
    if not isinstance(entitlements, dict):
        return frozenset()
    return frozenset(k for k in entitlements if isinstance(k, str))


def find_restricted_entitlement_keys(
    entitlements: dict[str, Any],
    extra_restricted_keys: set[str] | frozenset[str] = frozenset(),
) -> list[str]:
    """Return sorted entitlement keys incompatible with local ad-hoc signing."""
    return sorted(
        k
        for k in entitlements
        if k in ADHOC_RESTRICTED_ENTITLEMENT_KEYS
        or k in extra_restricted_keys
        or k.startswith(ADHOC_RESTRICTED_ENTITLEMENT_PREFIXES)
    )


def sanitize_entitlements_for_adhoc(
    entitlements: dict[str, Any],
    *,
    force_get_task_allow: bool = False,
    extra_restricted_keys: set[str] | frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Strip provisioning-bound restricted entitlements for ad-hoc re-signing."""
    cleaned = dict(entitlements)
    if cleaned or force_get_task_allow:
        for key in find_restricted_entitlement_keys(cleaned, extra_restricted_keys):
            cleaned.pop(key, None)
        # Ad-hoc signatures do not have a real Team ID. Under hardened runtime,
        # Electron's main process otherwise fails library validation when it loads
        # bundled frameworks, even when the whole bundle is signed consistently.
        cleaned["com.apple.security.cs.disable-library-validation"] = True
        if force_get_task_allow:
            # Required for Frida/task_for_pid against this process under SIP.
            cleaned["com.apple.security.get-task-allow"] = True
            cleaned.setdefault("com.apple.security.cs.allow-jit", True)
    return cleaned


def sign_path(
    path: Path,
    entitlements_dir: Path,
    *,
    hardened_runtime: bool = True,
    force_get_task_allow: bool = False,
    designated_requirement: str | None = None,
    restricted_entitlement_keys: set[str] | frozenset[str] = frozenset(),
) -> None:
    entitlements = load_entitlements(path)
    if entitlements is None:
        entitlements = {}
    entitlements = sanitize_entitlements_for_adhoc(
        entitlements,
        force_get_task_allow=force_get_task_allow,
        extra_restricted_keys=restricted_entitlement_keys,
    )

    cmd = [
        "codesign",
        "--force",
        "--sign",
        "-",
        "--timestamp=none",
    ]
    if hardened_runtime:
        cmd.extend(["--options", "runtime", "--preserve-metadata=identifier,flags"])
    if entitlements:
        entitlement_path = entitlements_dir / f"{abs(hash(path.as_posix()))}.plist"
        entitlement_path.write_bytes(plistlib.dumps(entitlements, fmt=plistlib.FMT_XML))
        cmd.extend(["--entitlements", str(entitlement_path)])
    if designated_requirement:
        cmd.extend(["-r", f"=designated => {designated_requirement}"])
    cmd.append(str(path))

    result = run(cmd, check=False)
    if result.returncode != 0:
        print(result.stdout, end="")
        raise SystemExit(f"Failed to re-sign: {path}")


def is_signable_file(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    if path.suffix in {".dylib", ".node", ".so"}:
        return True
    return os.access(path, os.X_OK)


def _collect_sign_targets(app: Path) -> tuple[list[Path], list[Path]]:
    contents = app / "Contents"
    bundle_targets: list[Path] = []
    file_targets: list[Path] = []
    for root, dirs, files in os.walk(contents):
        root_path = Path(root)
        for dirname in dirs:
            path = root_path / dirname
            if path.suffix in {".app", ".framework"}:
                bundle_targets.append(path)
        for filename in files:
            path = root_path / filename
            if is_signable_file(path):
                file_targets.append(path)
    return file_targets, bundle_targets


def resign_app(app: Path) -> None:
    start = time.perf_counter()
    log("Re-signing patched app with local ad-hoc signature, preserving entitlements")
    entitlements_dir = Path(tempfile.mkdtemp(prefix="claude-zh-cn-entitlements."))
    restricted_keys = load_provisioning_profile_entitlement_keys(app)
    file_targets, bundle_targets = _collect_sign_targets(app)

    try:
        # Sign nested Mach-O files first, then their containing bundles, then the outer app.
        log(f"  signing {len(file_targets)} executable files and {len(bundle_targets) + 1} bundles")
        sorted_file_targets = sorted(file_targets, key=lambda p: len(p.parts), reverse=True)
        for index, path in enumerate(sorted_file_targets, start=1):
            sign_path(path, entitlements_dir, restricted_entitlement_keys=restricted_keys)
            if index % 25 == 0 or index == len(sorted_file_targets):
                log(f"  signed {index}/{len(sorted_file_targets)} executable files ({elapsed_since(start)})")
        sorted_bundle_targets = sorted(bundle_targets, key=lambda p: len(p.parts), reverse=True)
        for index, path in enumerate(sorted_bundle_targets, start=1):
            sign_path(path, entitlements_dir, restricted_entitlement_keys=restricted_keys)
            if index % 10 == 0 or index == len(sorted_bundle_targets):
                log(f"  signed {index}/{len(sorted_bundle_targets)} nested bundles ({elapsed_since(start)})")
        # ShipIt validates downloaded updates against the installed app's designated
        # requirement. The ad-hoc default DR is a cdhash pin that no official update
        # can satisfy, which is why patched apps silently never install updates.
        # An identifier-only DR is satisfied by any official Claude release, so
        # auto-update keeps working (the update replaces the patch with the
        # official app; re-run the patch afterwards).
        bundle_id = app_bundle_identifier(app)
        if bundle_id:
            sign_path(
                app,
                entitlements_dir,
                designated_requirement=f'identifier "{bundle_id}"',
                restricted_entitlement_keys=restricted_keys,
            )
        else:
            log("  warning: CFBundleIdentifier not found; keeping default ad-hoc DR (auto-update will not install)")
            sign_path(app, entitlements_dir, restricted_entitlement_keys=restricted_keys)
    finally:
        shutil.rmtree(entitlements_dir, ignore_errors=True)
    log(f"Re-signed patched app in {elapsed_since(start)}")


def codesign_info(app: Path) -> dict[str, Any]:
    """Return a small codesign summary for *app* (best-effort)."""
    result = run(["codesign", "-dv", "--verbose=4", str(app)], check=False)
    text = (result.stdout or "") + (result.stderr or "")
    flags = ""
    for line in text.splitlines():
        if "flags=" in line:
            flags = line.split("flags=", 1)[-1].strip()
            break
    entitlements = load_entitlements(app) or {}
    return {
        "flags": flags,
        "adhoc": "adhoc" in flags or "Signature=adhoc" in text or "Signature=adhoc" in (result.stderr or ""),
        "hardened_runtime": "runtime" in flags,
        "get_task_allow": bool(entitlements.get("com.apple.security.get-task-allow")),
        "entitlements": entitlements,
        "raw": text,
    }










def clear_quarantine(app: Path) -> None:
    result = run(["xattr", "-dr", "com.apple.quarantine", str(app)], check=False)
    if result.returncode == 0:
        print("Cleared Gatekeeper quarantine attribute")


def safe_chown(path: Path, uid: int, gid: int) -> None:
    if hasattr(os, "chown") and path.exists():
        try:
            st = path.stat()
            if st.st_uid != uid or st.st_gid != gid:
                os.chown(path, uid, gid)
        except OSError:
            pass


def set_user_locale(user_home: Path, lang_code: str) -> None:
    """Write locale into Claude (+ Claude-3p if present) user config."""
    targets = [
        user_home / "Library/Application Support/Claude/config.json",
        user_home / "Library/Application Support/Claude-3p/config.json",
    ]
    sudo_uid = os.environ.get("SUDO_UID")
    sudo_gid = os.environ.get("SUDO_GID")
    if not (sudo_uid and sudo_gid) and hasattr(os, "geteuid") and os.geteuid() == 0:
        # macOS `do shell script ... with administrator privileges` does not
        # provide SUDO_UID/GID; preserve the owner of the requested home.
        owner = user_home.stat()
        sudo_uid, sudo_gid = str(owner.st_uid), str(owner.st_gid)

    for config in targets:
        if config.parent.name.startswith("Claude-3p") and not config.parent.exists():
            continue
        config.parent.mkdir(parents=True, exist_ok=True)
        if sudo_uid and sudo_gid:
            curr = config.parent
            while curr != user_home and curr.parent != curr:
                safe_chown(curr, int(sudo_uid), int(sudo_gid))
                curr = curr.parent
            safe_chown(config, int(sudo_uid), int(sudo_gid))
        data: dict[str, Any] = {}
        if config.exists():
            try:
                data = load_json(config)
                if not isinstance(data, dict):
                    data = {}
            except Exception:
                backup = config.with_suffix(".json.bak-invalid")
                shutil.copy2(config, backup)
                print(f"Existing config was not valid JSON; backed up to {backup}")
                data = {}
        if data.get("locale") == lang_code:
            print(f"Claude config locale already {lang_code}: {config}")
            continue
        data["locale"] = lang_code
        save_json(config, data)
        try:
            os.chmod(config, 0o600)
        except OSError:
            pass
        if sudo_uid and sudo_gid:
            safe_chown(config, int(sudo_uid), int(sudo_gid))
        print(f"Set Claude config locale: {config} -> {lang_code}")

    third_party_dir = user_home / "Library/Application Support/Claude-3p"
    if third_party_dir.is_dir():
        for account_settings in sorted(third_party_dir.rglob("cowork_account_settings.json")):
            if not account_settings.is_file():
                continue
            try:
                settings_data = load_json(account_settings)
            except Exception:
                continue
            if not isinstance(settings_data, dict):
                continue
            profile = settings_data.get("__account_profile")
            if not isinstance(profile, dict) or "locale" not in profile:
                continue
            if profile.get("locale") == lang_code:
                continue
            profile["locale"] = lang_code
            save_json(account_settings, settings_data)
            try:
                os.chmod(account_settings, 0o600)
            except OSError:
                pass
            if sudo_uid and sudo_gid:
                safe_chown(account_settings, int(sudo_uid), int(sudo_gid))
            print(f"Set Claude-3p account locale: {account_settings} -> {lang_code}")




def chown_to_sudo_user(path: Path) -> None:
    sudo_uid = os.environ.get("SUDO_UID")
    sudo_gid = os.environ.get("SUDO_GID")
    if sudo_uid and sudo_gid and path.exists():
        safe_chown(path, int(sudo_uid), int(sudo_gid))


def load_json_object_or_backup(path: Path, dry_run: bool = False) -> dict[str, Any]:
    if not path.exists():
        return {}
    try:
        data = load_json(path)
        if isinstance(data, dict):
            return data
        raise ValueError("JSON root is not an object")
    except Exception:
        backup = path.with_suffix(path.suffix + ".bak-invalid")
        if dry_run:
            print(f"[dry-run] Existing config is not valid JSON; would back up to {backup}")
        else:
            shutil.copy2(path, backup)
        return {}


def ensure_config_library_entry(meta: dict[str, Any], config_id: str) -> None:
    meta["appliedId"] = config_id
    entries = meta.get("entries")
    if not isinstance(entries, list):
        entries = []
        meta["entries"] = entries
    for entry in entries:
        if isinstance(entry, dict) and entry.get("id") == config_id:
            return
    entries.append({"id": config_id, "name": "Default"})


def get_existing_third_party_config(user_home: Path, dry_run: bool = False) -> tuple[Path, Path, dict[str, Any]] | None:
    config_library = user_home / "Library/Application Support/Claude-3p/configLibrary"
    meta_path = config_library / "_meta.json"
    if not meta_path.exists():
        return None

    meta = load_json_object_or_backup(meta_path, dry_run=dry_run)
    applied_id = meta.get("appliedId")
    config_id = str(applied_id) if isinstance(applied_id, str) and applied_id.strip() else ""
    if not config_id:
        return None

    config_path = config_library / f"{config_id}.json"
    if not config_path.exists():
        return None

    return meta_path, config_path, meta


def set_third_party_config_auto_updates(user_home: Path, enabled: bool, dry_run: bool = False) -> bool:
    existing = get_existing_third_party_config(user_home, dry_run=dry_run)
    if existing is None:
        return False

    meta_path, config_path, meta = existing
    config = load_json_object_or_backup(config_path, dry_run=dry_run)
    config["disableAutoUpdates"] = not enabled
    ensure_config_library_entry(meta, config_path.stem)

    state = "允许" if enabled else "禁止"
    if dry_run:
        print(f"[dry-run] Would update Claude-3p config and {state}自动更新: {config_path}")
        return True

    save_json(config_path, config)
    save_json(meta_path, meta)
    chown_to_sudo_user(config_path)
    chown_to_sudo_user(meta_path)

    print("允许更新成功" if enabled else "禁止更新成功")
    return True


def managed_preferences_user_name(user_home: Path) -> str:
    sudo_user = os.environ.get("SUDO_USER")
    if sudo_user and sudo_user != "root":
        return sudo_user
    return user_home.name


def set_macos_managed_auto_updates(user_home: Path, enabled: bool, dry_run: bool = False) -> bool:
    user_name = managed_preferences_user_name(user_home)
    plist_path = Path("/Library/Managed Preferences") / user_name / "com.anthropic.claudefordesktop.plist"
    data: dict[str, Any] = {}
    if plist_path.exists():
        try:
            with plist_path.open("rb") as f:
                loaded = plistlib.load(f)
            if isinstance(loaded, dict):
                data = loaded
            else:
                raise ValueError("plist root is not a dictionary")
        except Exception:
            backup = plist_path.with_suffix(plist_path.suffix + ".bak-invalid")
            if dry_run:
                print(f"[dry-run] Existing managed plist is invalid; would back up to {backup}")
            else:
                shutil.copy2(plist_path, backup)

    state = "允许" if enabled else "禁止"
    plist_existed = plist_path.exists()
    if enabled:
        data.pop("disableAutoUpdates", None)
    else:
        data["disableAutoUpdates"] = True

    if dry_run:
        action = "remove disableAutoUpdates from" if enabled else "write disableAutoUpdates=true to"
        print(f"[dry-run] Would {action} Claude Desktop managed policy and {state}自动更新: {plist_path}")
        return True

    if enabled and not plist_existed:
        print("允许更新成功")
        print(f"Claude Desktop managed policy was already absent: {plist_path}")
        return True

    plist_path.parent.mkdir(parents=True, exist_ok=True)
    with plist_path.open("wb") as f:
        plistlib.dump(data, f, sort_keys=True)
    os.chmod(plist_path, 0o644)
    print("允许更新成功" if enabled else "禁止更新成功")
    print(f"Updated Claude Desktop managed policy: {plist_path}")
    return True


def set_auto_updates(user_home: Path, enabled: bool, dry_run: bool = False) -> bool:
    if set_third_party_config_auto_updates(user_home, enabled=enabled, dry_run=dry_run):
        return True
    return set_macos_managed_auto_updates(user_home, enabled=enabled, dry_run=dry_run)


def read_skill_frontmatter(skill_md: Path) -> dict[str, str]:
    text = skill_md.read_text(encoding="utf-8")
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return {}

    end = None
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            end = index
            break
    if end is None:
        return {}

    data: dict[str, str] = {}
    key = ""
    value_lines: list[str] = []

    def flush() -> None:
        nonlocal key, value_lines
        if key:
            data[key] = "\n".join(line.strip() for line in value_lines).strip()
        key = ""
        value_lines = []

    for raw_line in lines[1:end]:
        if not raw_line.strip():
            if key and value_lines:
                value_lines.append("")
            continue
        if raw_line[:1].isspace():
            if key:
                value_lines.append(raw_line.strip())
            continue
        match = re.match(r"^([A-Za-z0-9_-]+):(?:\s*(.*))?$", raw_line)
        if not match:
            continue
        flush()
        key = match.group(1)
        value = (match.group(2) or "").strip()
        value_lines = [value] if value else []
    flush()
    return data


def discover_cc_switch_skills(skills_dir: Path) -> list[dict[str, Any]]:
    if not skills_dir.exists():
        raise SystemExit(f"CC Switch skills directory not found: {skills_dir}")
    if not skills_dir.is_dir():
        raise SystemExit(f"CC Switch skills path is not a directory: {skills_dir}")

    skills: list[dict[str, Any]] = []
    for path in sorted(skills_dir.iterdir(), key=lambda item: item.name):
        if not path.is_dir():
            continue
        skill_md = path / "SKILL.md"
        if not skill_md.is_file():
            continue
        frontmatter = read_skill_frontmatter(skill_md)
        name = frontmatter.get("name", "").strip() or path.name
        if not name:
            continue
        if "/" in name or "\\" in name or name in {".", ".."}:
            print(f"Invalid skill name, skipped: {name}")
            continue
        description = frontmatter.get("description", "").strip()
        skills.append({"name": name, "description": description, "path": path})
    return skills


def find_claude_desktop_skills_plugin_root(user_home: Path) -> Path:
    base = user_home / "Library/Application Support/Claude-3p/local-agent-mode-sessions/skills-plugin"
    if not base.exists():
        raise SystemExit(f"Claude Desktop skills-plugin directory not found: {base}")

    candidates: list[Path] = []
    for org_dir in sorted(base.iterdir(), key=lambda item: item.name):
        if not org_dir.is_dir():
            continue
        for plugin_dir in sorted(org_dir.iterdir(), key=lambda item: item.name):
            if (
                plugin_dir.is_dir()
                and (plugin_dir / "manifest.json").is_file()
                and (plugin_dir / "skills").is_dir()
            ):
                candidates.append(plugin_dir)

    if not candidates:
        raise SystemExit(f"No Claude Desktop skills plugin root found under: {base}")
    return max(candidates, key=lambda path: (path / "manifest.json").stat().st_mtime)


def load_skills_manifest(manifest_path: Path, dry_run: bool = False) -> dict[str, Any]:
    data = load_json_object_or_backup(manifest_path, dry_run=dry_run)
    skills = data.get("skills")
    if not isinstance(skills, list):
        data["skills"] = []
    return data


def sync_cc_switch_skills(user_home: Path, skills_dir: Path, dry_run: bool = False) -> bool:
    plugin_root = find_claude_desktop_skills_plugin_root(user_home)
    desktop_skills_dir = plugin_root / "skills"
    manifest_path = plugin_root / "manifest.json"
    manifest = load_skills_manifest(manifest_path, dry_run=dry_run)
    manifest_skills = manifest["skills"]
    existing_manifest_names = {
        str(item.get("name"))
        for item in manifest_skills
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    }

    cc_skills = discover_cc_switch_skills(skills_dir)
    now = dt.datetime.now(dt.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    added = 0
    skipped = 0

    print(f"Claude Desktop skills plugin: {plugin_root}")
    print(f"CC Switch skills source: {skills_dir}")

    for skill in cc_skills:
        name = str(skill["name"])
        source = Path(skill["path"])
        target = desktop_skills_dir / name

        if target.exists() or target.is_symlink() or name in existing_manifest_names:
            print(f"已存在，跳过: {name}")
            skipped += 1
            continue

        print(f"{'[dry-run] Would sync' if dry_run else '同步'}: {name} -> {source}")
        if not dry_run:
            os.symlink(source, target, target_is_directory=True)
        manifest_skills.append(
            {
                "skillId": name,
                "name": name,
                "description": str(skill["description"]),
                "creatorType": "user",
                "syncManaged": False,
                "updatedAt": now,
                "enabled": True,
            }
        )
        existing_manifest_names.add(name)
        added += 1

    if added:
        manifest["lastUpdated"] = int(time.time() * 1000)
        backup = manifest_path.with_name("manifest.json.bak-before-cc-switch-sync")
        if dry_run:
            print(f"[dry-run] Would back up manifest to: {backup}")
            print(f"[dry-run] Would update manifest: {manifest_path}")
        else:
            shutil.copy2(manifest_path, backup)
            chown_to_sudo_user(backup)
            save_json(manifest_path, manifest)
            chown_to_sudo_user(manifest_path)

    print(f"同步完成：新增 {added} 个，跳过 {skipped} 个。")
    if dry_run:
        print("[dry-run] 未写入任何文件。")
    return True


def path_is_within(path: Path, parent: Path) -> bool:
    try:
        path.relative_to(parent)
        return True
    except ValueError:
        return False


def unsync_cc_switch_skills(user_home: Path, skills_dir: Path, dry_run: bool = False) -> bool:
    plugin_root = find_claude_desktop_skills_plugin_root(user_home)
    desktop_skills_dir = plugin_root / "skills"
    manifest_path = plugin_root / "manifest.json"
    manifest = load_skills_manifest(manifest_path, dry_run=dry_run)
    manifest_skills = manifest["skills"]
    cc_skills = discover_cc_switch_skills(skills_dir)
    cc_root = skills_dir.resolve()
    removed_names: set[str] = set()
    skipped = 0

    print(f"Claude Desktop skills plugin: {plugin_root}")
    print(f"CC Switch skills source: {skills_dir}")

    for skill in cc_skills:
        name = str(skill["name"])
        target = desktop_skills_dir / name
        if not target.is_symlink():
            print(f"不是 CC Switch 同步软链接，跳过: {name}")
            skipped += 1
            continue

        try:
            resolved_target = target.resolve(strict=False)
        except OSError:
            print(f"无法解析软链接，跳过: {target}")
            skipped += 1
            continue

        if not path_is_within(resolved_target, cc_root):
            print(f"软链接目标不在 CC Switch skills 目录内，跳过: {name}")
            skipped += 1
            continue

        print(f"{'[dry-run] Would remove sync' if dry_run else '删除同步'}: {name} -> {resolved_target}")
        if not dry_run:
            target.unlink()
        removed_names.add(name)

    if removed_names:
        kept_skills = [
            item
            for item in manifest_skills
            if not (
                isinstance(item, dict)
                and isinstance(item.get("name"), str)
                and item.get("name") in removed_names
            )
        ]
        removed_manifest_count = len(manifest_skills) - len(kept_skills)
        manifest["skills"] = kept_skills
        manifest["lastUpdated"] = int(time.time() * 1000)
        backup = manifest_path.with_name("manifest.json.bak-before-cc-switch-sync")
        if dry_run:
            print(f"[dry-run] Would remove {removed_manifest_count} manifest entries")
            print(f"[dry-run] Would back up manifest to: {backup}")
            print(f"[dry-run] Would update manifest: {manifest_path}")
        else:
            shutil.copy2(manifest_path, backup)
            chown_to_sudo_user(backup)
            save_json(manifest_path, manifest)
            chown_to_sudo_user(manifest_path)
        print(f"取消同步完成：删除 {len(removed_names)} 个软链接，删除 {removed_manifest_count} 条 manifest 记录，跳过 {skipped} 个。")
    else:
        print(f"取消同步完成：删除 0 个，跳过 {skipped} 个。")

    if dry_run:
        print("[dry-run] 未写入任何文件。")
    return True


def backup_and_replace(original: Path, patched: Path, dry_run: bool) -> Path:
    start = time.perf_counter()
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    backup = original.with_name(f"Claude.backup-before-zh-CN-{stamp}.app")
    if dry_run:
        print(f"[dry-run] Would move {original} -> {backup}")
        print(f"[dry-run] Would move {patched} -> {original}")
        return backup

    log(f"Backing up current app: {backup}")
    shutil.move(str(original), str(backup))
    log(f"Installing patched app: {original}")
    shutil.move(str(patched), str(original))
    log(f"Replaced app in {elapsed_since(start)}")
    return backup


def remove_path(path: Path) -> None:
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


def find_app_backups(app: Path) -> list[Path]:
    return sorted(path for path in app.parent.glob(BACKUP_GLOB) if path.is_dir())


def bundle_version(app: Path) -> str:
    """Return the app bundle version, or "0" when it cannot be read."""
    info_plist = app / "Contents/Info.plist"
    try:
        with info_plist.open("rb") as f:
            info = plistlib.load(f)
    except Exception:
        return "0"
    for key in ("CFBundleShortVersionString", "CFBundleVersion"):
        value = info.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return "0"


def version_key(value: str) -> tuple[int, ...]:
    """Numeric sort key for versions like "1.2" or "1.46388.3"."""
    parts = [int(part) for part in re.findall(r"\d+", value)]
    return tuple(parts + [0] * (3 - len(parts)))


def _official_signature(info: dict[str, Any]) -> bool:
    """Classify a codesign_info() result as an unpatched official build."""
    if info.get("adhoc"):
        return False
    return "Authority=Developer ID Application" in info.get("raw", "")


def is_officially_signed(app: Path) -> bool:
    """True when *app* still carries its official Developer ID signature.

    The patcher always re-signs with an ad-hoc signature, so a non-official
    signature means the on-disk app was patched (or Frida-prepared) by this
    toolchain and only a backup restore brings back clean official resources.
    Anything unreadable counts as non-official to stay conservative.
    """
    try:
        return _official_signature(codesign_info(app))
    except Exception:
        return False


def preinstall_should_restore(app: Path) -> bool:
    """True when the installed app needs a backup restore before re-patching.

    Auto-update replaces the patched app with an official build, so an
    officially signed install is never restored: restoring would downgrade
    Claude to a stale backup and delete the fresh version (issue #156).
    """
    return not (app.exists() and is_officially_signed(app))


def select_backup(backups: list[Path]) -> Path:
    """Pick the backup with the highest bundled version (name as tie-breaker).

    Restoring the oldest backup could downgrade Claude below the currently
    installed version; the highest-version backup is the safest official
    snapshot to fall back to.
    """
    return max(backups, key=lambda path: (version_key(bundle_version(path)), path.name))


def prune_stale_backups(app: Path, keep: Path, dry_run: bool) -> None:
    """Delete all zh-CN app backups except *keep*."""
    for path in find_app_backups(app):
        if path == keep:
            continue
        if dry_run:
            print(f"[dry-run] Would delete stale backup: {path}")
            continue
        print(f"Deleting stale backup: {path}")
        remove_path(path)


def restore_backup(app: Path, dry_run: bool) -> Path:
    backups = find_app_backups(app)
    if not backups:
        raise SystemExit(f"No Claude backup found in {app.parent}: {BACKUP_GLOB}")

    backup = select_backup(backups)
    extra_backups = [path for path in backups if path != backup]
    stamp = dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    current_tmp = app.with_name(f"Claude.restore-current-{stamp}.app")

    if dry_run:
        if app.exists():
            print(f"[dry-run] Would move current app {app} -> {current_tmp}")
        print(f"[dry-run] Would restore backup {backup} -> {app}")
        for extra_backup in extra_backups:
            print(f"[dry-run] Would delete extra backup: {extra_backup}")
        return backup

    if app.exists():
        print(f"Moving current app aside: {current_tmp}")
        shutil.move(str(app), str(current_tmp))

    try:
        print(f"Restoring backup: {backup}")
        shutil.move(str(backup), str(app))
    except Exception:
        if current_tmp.exists() and not app.exists():
            shutil.move(str(current_tmp), str(app))
        raise

    if current_tmp.exists():
        print(f"Removing replaced app: {current_tmp}")
        remove_path(current_tmp)
    for extra_backup in extra_backups:
        print(f"Deleting extra backup: {extra_backup}")
        remove_path(extra_backup)
    return backup


def verify_electron_asar_integrity(app: Path) -> None:
    info_plist = app / "Contents/Info.plist"
    with info_plist.open("rb") as f:
        info = plistlib.load(f)
    integrity = info.get("ElectronAsarIntegrity", {})
    if not isinstance(integrity, dict):
        raise SystemExit("Unsupported ElectronAsarIntegrity shape in Info.plist.")

    targets = [("Resources/app.asar", app / APP_ASAR_REL)]
    frontend_asar = app / FRONTEND_ASAR_REL
    if frontend_asar.is_file():
        targets.append(("Resources/ion-dist.asar", frontend_asar))

    for key, asar_path in targets:
        entry = integrity.get(key)
        # app.asar 必须由官方声明；ion-dist.asar 仅在应用声明了完整性时才校验。
        if not isinstance(entry, dict):
            if key == "Resources/app.asar":
                raise SystemExit(f"Electron {key} integrity entry is missing from Info.plist.")
            continue
        data = asar_path.read_bytes()
        _header_size, header_string, _header = read_asar_header(data, asar_path)
        expected = asar_header_hash(header_string)
        actual = entry.get("hash")
        if actual != expected:
            raise SystemExit(
                f"Electron {key} integrity mismatch: "
                f"Info.plist has {actual!r}, expected {expected}."
            )
        print(f"Verified Electron {key} integrity")
    verify_integrity_digest_slot(app, integrity)




def read_frontend_entry(app: Path, relative: str) -> bytes | None:
    """Read one frontend file whether it lives in ion-dist/ or ion-dist.asar."""
    asar = app / FRONTEND_ASAR_REL
    if asar.is_file():
        data = asar.read_bytes()
        header_size, _header_string, header = read_asar_header(data, asar)
        return read_asar_entry(data, header_size, header, relative)
    path = app / FRONTEND_DIR_REL / relative
    return path.read_bytes() if path.is_file() else None


def verify(app: Path, lang_code: str) -> None:
    start = time.perf_counter()
    raw = read_frontend_entry(app, f"i18n/{lang_code}.json")
    if raw is None:
        raise SystemExit(f"Missing frontend i18n catalog: i18n/{lang_code}.json")
    data = json.loads(raw.decode("utf-8"))
    values = [v for v in data.values() if isinstance(v, str)]
    chinese = sum(1 for v in values if re.search(r"[\u4e00-\u9fff]", v))
    print(f"Verified frontend {lang_code} JSON: {chinese}/{len(values)} strings contain Chinese")

    if read_frontend_entry(app, "i18n/dynamic/en-US.json") is not None:
        if read_frontend_entry(app, f"i18n/dynamic/{lang_code}.json") is None:
            raise SystemExit(
                f"Missing required dynamic i18n catalog: i18n/dynamic/{lang_code}.json; "
                "Claude >= 2.9939.2 fails to load the language without it."
            )
        print(f"Verified frontend dynamic {lang_code} catalog exists")

    verify_electron_asar_integrity(app)

    verify_result = run(["codesign", "--verify", "--deep", "--strict", "--verbose=2", str(app)], check=False)
    if verify_result.returncode == 0:
        print("Verified app signature")
    else:
        print("App signature verification failed:")
        print(verify_result.stdout, end="")
        raise SystemExit("Refusing to install an app with an invalid signature.")

    entitlements = read_entitlements(app)
    if "com.apple.security.virtualization" in entitlements:
        print("Verified virtualization entitlement")
    else:
        raise SystemExit("Virtualization entitlement is missing after re-signing.")

    main_entitlements = load_entitlements(app)
    restricted_keys = load_provisioning_profile_entitlement_keys(app)
    remaining_restricted = find_restricted_entitlement_keys(main_entitlements, restricted_keys)
    if remaining_restricted:
        raise SystemExit(
            "Restricted entitlements remain after ad-hoc re-signing (would fail macOS AMFI -424): "
            + ", ".join(remaining_restricted)
        )
    print("Verified no restricted entitlements remain for ad-hoc signature")

    result = run(["codesign", "-dv", str(app)], check=False).stdout
    for line in result.splitlines():
        if line.startswith("TeamIdentifier="):
            print(line)
    log(f"Verification finished in {elapsed_since(start)}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Patch Claude Desktop with Chinese language resources.")
    parser.add_argument("--app", type=Path, default=APP_DEFAULT, help="Path to Claude.app")
    parser.add_argument("--user-home", type=Path, default=Path.home(), help="Home directory whose Claude config should be updated")
    parser.add_argument("--lang", choices=["zh-CN", "zh-TW", "zh-HK"], default="zh-CN", help="Language code to install (default: zh-CN)")
    parser.add_argument("--dry-run", action="store_true", help="Prepare and verify a patched temp app, but do not replace /Applications/Claude.app")
    parser.add_argument("--launch", action="store_true", help="Launch Claude after installation")
    parser.add_argument("--restore", action="store_true", help="Restore the latest macOS app backup and delete other backups")
    parser.add_argument(
        "--restore-if-backup-exists",
        action="store_true",
        help="Before install, restore the latest app backup when the installed app is patched; skip when it is an official build",
    )
    parser.add_argument(
        "--skip-asar-patch",
        action="store_true",
        help="Deprecated and ignored: this localization no longer modifies app.asar",
    )
    parser.add_argument(
        "--set-auto-updates",
        choices=["enabled", "disabled"],
        help="Only update Claude Desktop auto-update setting, then exit",
    )
    parser.add_argument(
        "--sync-cc-switch-skills",
        action="store_true",
        help="Link missing CC Switch skills into Claude Desktop and update the skills manifest, then exit",
    )
    parser.add_argument(
        "--unsync-cc-switch-skills",
        action="store_true",
        help="Remove CC Switch skill symlinks from Claude Desktop and update the skills manifest, then exit",
    )
    parser.add_argument(
        "--cc-switch-skills-dir",
        type=Path,
        help="CC Switch skills directory (default: USER_HOME/.cc-switch/skills)",
    )
    args = parser.parse_args()

    if args.set_auto_updates:
        set_auto_updates(
            args.user_home,
            enabled=args.set_auto_updates == "enabled",
            dry_run=args.dry_run,
        )
        return 0

    if args.sync_cc_switch_skills:
        sync_cc_switch_skills(
            args.user_home,
            args.cc_switch_skills_dir or args.user_home / ".cc-switch/skills",
            dry_run=args.dry_run,
        )
        return 0

    if args.unsync_cc_switch_skills:
        unsync_cc_switch_skills(
            args.user_home,
            args.cc_switch_skills_dir or args.user_home / ".cc-switch/skills",
            dry_run=args.dry_run,
        )
        return 0

    try:
        in_applications = args.app.resolve().as_posix().startswith("/Applications/")
    except Exception:
        in_applications = str(args.app).startswith("/Applications/")
    if os.geteuid() != 0 and in_applications and not args.dry_run:
        print("This usually needs sudo because /Applications is protected.", file=sys.stderr)

    if args.restore:
        if args.dry_run:
            print("[dry-run] Claude will not be quit.")
        else:
            quit_claude()
        restored = restore_backup(args.app, args.dry_run)
        if args.dry_run:
            print(f"[dry-run] Would set Claude config locale under: {args.user_home} to en-US")
        else:
            set_user_locale(args.user_home, "en-US")
            print(f"Restored from backup: {restored}")
            if args.launch:
                run(["open", "-a", str(args.app)], check=False)
        print("Done. Claude Desktop has been restored from the latest backup.")
        return 0

    if args.restore_if_backup_exists:
        if not find_app_backups(args.app):
            print(f"No Claude backup found in {args.app.parent}: {BACKUP_GLOB}; skipping pre-install restore.")
            return 0
        if not preinstall_should_restore(args.app):
            # Auto-update replaces the patched app with an official build, so a
            # lingering backup is stale here. Restoring it would downgrade Claude
            # and delete the fresh version (issue #156); patch this app directly.
            print(
                f"Officially signed app detected: {args.app} "
                f"(version {bundle_version(args.app)}); skipping pre-install restore."
            )
            return 0
        if args.dry_run:
            print("[dry-run] Claude will not be quit.")
        else:
            quit_claude()
        restored = restore_backup(args.app, args.dry_run)
        if not args.dry_run:
            print(f"Restored from backup before install: {restored}")
        print("Done. Existing Chinese patch has been cleared before install.")
        return 0

    lang_code = args.lang
    config = get_language_config(lang_code)
    label = config["label"]

    require_file(config["frontend_translation"])
    require_file(config["frontend_hardcoded"])
    require_file(config["desktop_translation"])
    require_file(config["localizable_strings"])
    if not args.app.exists():
        raise SystemExit(f"Claude.app not found: {args.app}")
    require_virtualization_entitlement(args.app)

    if args.dry_run:
        print("[dry-run] Claude will not be quit.")
    else:
        quit_claude()
    tmp_root = Path(tempfile.mkdtemp(prefix=f"claude-{lang_code}-patch."))
    patched_app = tmp_root / "Claude.app"

    copy_app(args.app, patched_app)
    runtime_locale = resolve_runtime_locale(patched_app, lang_code)
    log(f"Runtime locale: {runtime_locale} (resource pack: {lang_code})")
    frontend_target = prepare_frontend_target(patched_app)
    try:
        patch_language_whitelist(patched_app, runtime_locale)
        patch_frontend_index_html(patched_app, lang_code, runtime_locale)
        installed_frame = install_frame_shell_locale_in(
            patched_app / FRONTEND_DIR_REL, lang_code, runtime_locale
        )
        if installed_frame:
            log(f"Installed frame-shell {runtime_locale}: {installed_frame} messages")
        patch_hardcoded_frontend_strings(patched_app, lang_code)
        patch_slash_command_menu(patched_app, lang_code)
        patch_language_display_names(patched_app)
        merge_frontend_locale(patched_app, lang_code, runtime_locale)
        install_desktop_locale(patched_app, lang_code, runtime_locale)
        install_statsig_locale(patched_app, lang_code, runtime_locale)
        install_dynamic_locale(patched_app, lang_code, runtime_locale)
        finalize_frontend_target(patched_app, frontend_target)
    finally:
        cleanup_frontend_target(frontend_target)
    patch_desktop_shell_asar(patched_app, lang_code, runtime_locale)
    resign_app(patched_app)
    clear_quarantine(patched_app)
    if args.dry_run:
        print(f"[dry-run] Would set Claude config locale under: {args.user_home} -> {runtime_locale}")
    else:
        set_user_locale(args.user_home, runtime_locale)
    verify(patched_app, runtime_locale)

    backup = backup_and_replace(args.app, patched_app, args.dry_run)
    if not args.dry_run:
        print(f"Backup kept at: {backup}")
        prune_stale_backups(args.app, keep=backup, dry_run=False)
        if args.launch:
            run(["open", "-a", str(args.app)], check=False)

    print(f"Done. Select Language -> {label} in Claude if it is not already selected.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
