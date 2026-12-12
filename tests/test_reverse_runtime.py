"""英文反向层的行为回归：语言判断与整页重载。

背景：反向层原来先看界面文字采样再下结论。Code 会话里英文聊天、代码或
文档较多时，中文界面会被误判成英文，启动还原后下一轮又判回中文并
`location.reload()`，表现为整页白屏刷新。现在 spa:locale 是权威信号，
重载只由明确的“切到中文”触发。
"""
from __future__ import annotations

import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("linux_patcher", ROOT / "scripts/patch_linux_asar.py")
patcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patcher)

HARNESS_PRE = r"""
const LOCALE = process.env.LOCALE;
const store = {"spa:locale": LOCALE};
globalThis.localStorage = {getItem: (key) => (key in store ? store[key] : null)};
let reloads = 0;
globalThis.location = {reload() { reloads += 1; }};
globalThis.NodeFilter = {SHOW_TEXT: 4};
globalThis.MutationObserver = class { observe() {} };
const nodes = [];
function makeLeaf(tag, text) {
  const el = {
    nodeType: 1, tagName: tag.toUpperCase(), isContentEditable: false,
    closest() { return null; }, querySelectorAll() { return []; },
    getAttribute() { return null; }, setAttribute() {},
  };
  if (text !== undefined) {
    const node = {nodeType: 3, nodeValue: text, parentElement: el};
    nodes.push(node);
    el.text = node;
  }
  return el;
}
const body = makeLeaf("body");
const english = ["Settings", "Search", "Theme", "Sessions"];
for (let i = 0; i < 12; i += 1) body["blank" + i] = makeLeaf("span", english[i % english.length]);
const zhNode = makeLeaf("span", "退出登录");
globalThis.document = {
  documentElement: {
    lang: LOCALE, nodeType: 1, closest() { return null; }, querySelectorAll() { return []; },
  },
  body,
  createTreeWalker() {
    let index = 0;
    return {nextNode() { return index < nodes.length ? nodes[index++] : null; }};
  },
};
globalThis.window = globalThis;
globalThis.addEventListener = () => {};
let tick = null;
globalThis.setInterval = (fn) => { tick = fn; return 1; };
globalThis.setTimeout = () => 1;
"""

HARNESS_POST = r"""
for (let i = 0; i < 3; i += 1) { if (tick) tick(); }
const value = zhNode.text.nodeValue;
if (process.env.EXPECT === "zh") {
  if (reloads !== 0) throw new Error("reloaded in zh mode: " + reloads);
  if (value !== "退出登录") throw new Error("zh UI text was reversed: " + value);
} else {
  if (reloads !== 0) throw new Error("unexpected reload in en mode: " + reloads);
  if (value !== "Log out") throw new Error("en reverse failed: " + value);
}
console.log("ok");
"""


def payload() -> str:
    mapping, fragments, rules = patcher._reverse_map_for("zh-CN")
    encode = lambda data: json.dumps(data, ensure_ascii=False, separators=(",", ":"))  # noqa: E731
    return (
        patcher._REVERSE_SCRIPT.replace("__CLAUDE_ZH_REVERSE_MAP__", encode(mapping))
        .replace("__CLAUDE_ZH_REVERSE_FRAGMENTS__", encode(fragments))
        .replace("__CLAUDE_ZH_REVERSE_REGEX__", encode(rules))
    )


class ReverseRuntimeTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node is required to run the reverse layer")
    def run_script(self, script: str, locale: str, expect: str) -> None:
        with tempfile.NamedTemporaryFile("w", suffix=".cjs", delete=False, encoding="utf-8") as handle:
            handle.write(script)
            path = handle.name
        try:
            result = subprocess.run(
                ["node", path],
                env={**os.environ, "LOCALE": locale, "EXPECT": expect},
                capture_output=True,
                text=True,
            )
        finally:
            os.unlink(path)
        if result.returncode != 0:
            self.fail((result.stderr or result.stdout)[-2000:])

    def run_layer(self, locale: str, expect: str) -> None:
        self.run_script(HARNESS_PRE + payload() + HARNESS_POST, locale, expect)

    def test_chinese_ui_with_english_heavy_page_does_not_start_or_reload(self):
        """中文界面即使整页英文内容很多，也不能启动还原或刷新。"""
        self.run_layer("zh-Hans", "zh")

    def test_english_ui_still_restores_hardcoded_text(self):
        """英文界面仍要把静态注入的中文还原成英文。"""
        self.run_layer("en-US", "en")

    def test_generated_asset_runs_as_injected(self):
        """Windows 注入的是预生成资源文件，文件头与 BEGIN/END 标记不能影响执行。"""
        asset = (ROOT / "resources" / "reverse-zh-CN.js").read_text(encoding="utf-8")
        self.run_script(HARNESS_PRE + asset + HARNESS_POST, "en-US", "en")


if __name__ == "__main__":
    unittest.main()
