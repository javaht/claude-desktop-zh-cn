"""运行时动态补译层的生成资源、macOS 注入与三地中英切换行为。"""
import contextlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "dynamic_layer_patcher", ROOT / "scripts/patch_claude_zh_cn.py"
)
patcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patcher)

HEADER = (
    "// 自动生成，请勿手改：由 scripts/build_dynamic_layer.py 根据 "
    "resources/frontend-runtime-zh.json 的 dynamicMessages 生成。\n"
)


class DynamicLayerAssetTests(unittest.TestCase):
    def test_generated_assets_match_shared_builder(self):
        catalog = patcher.load_json(ROOT / "resources/frontend-runtime-zh.json")
        key_sets = {
            code: set(entries["dynamicMessages"])
            for code, entries in catalog.items()
        }
        self.assertEqual(key_sets["zh-CN"], key_sets["zh-TW"])
        self.assertEqual(key_sets["zh-CN"], key_sets["zh-HK"])
        for lang in ("zh-CN", "zh-TW", "zh-HK"):
            payload = patcher.build_dynamic_payload(lang)
            self.assertIn(patcher.DYNAMIC_UI_MARKER, payload)
            self.assertNotIn("__CLAUDE_ZH_", payload)
            asset = ROOT / "resources" / f"dynamic-{lang}.js"
            self.assertTrue(asset.is_file(), asset)
            self.assertEqual(
                asset.read_text(encoding="utf-8"),
                HEADER + payload,
                f"{lang} 动态补译层资源已过期，请运行 scripts/build_dynamic_layer.py",
            )

    def test_macos_install_injects_dynamic_layer_idempotently(self):
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp) / "assets"
            assets.mkdir()
            shared = assets / "shared-0-test.js"
            shared.write_text('const sharedChunk="shared";', encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                status, name, count = patcher.install_dynamic_ui_layer_in_assets(
                    assets, "zh-TW"
                )
            self.assertEqual((status, name, count), ("injected", "shared-0-test.js", 1))
            text = shared.read_text(encoding="utf-8")
            self.assertTrue(text.startswith('const sharedChunk="shared";\n'))
            self.assertIn(patcher.DYNAMIC_UI_MARKER, text)
            self.assertIn(
                json.dumps(
                    patcher.dynamic_messages("zh-TW")[
                        next(iter(patcher.dynamic_messages("zh-TW")))
                    ],
                    ensure_ascii=False,
                )[1:-1],
                text,
            )
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(
                    patcher.install_dynamic_ui_layer_in_assets(assets, "zh-TW"),
                    ("already", "shared-0-test.js", 1),
                )
            self.assertEqual(shared.read_text(encoding="utf-8"), text)

            empty = Path(tmp) / "empty"
            empty.mkdir()
            self.assertEqual(
                patcher.install_dynamic_ui_layer_in_assets(empty, "zh-HK"),
                ("missing", "", 1),
            )

    def test_patch_frontend_runtime_installs_layer_on_macos_layout(self):
        fixture = ROOT / "tests/fixtures/frontend-locale"
        with tempfile.TemporaryDirectory() as tmp:
            assets = Path(tmp) / "assets"
            assets.mkdir()
            for file in fixture.glob("*.js"):
                shutil.copy2(file, assets / file.name)
            shared = assets / "shared-0-test.js"
            shared.write_text('const sharedChunk="shared";', encoding="utf-8")
            with contextlib.redirect_stdout(io.StringIO()):
                patcher.patch_frontend_runtime(assets, "zh-HK")
            text = shared.read_text(encoding="utf-8")
            self.assertIn(patcher.DYNAMIC_UI_MARKER, text)
            self.assertIn("自動模式的內置安全檢查", text)
            self.assertTrue(
                (assets / patcher.FRONTEND_RUNTIME_FILE).is_file()
            )
            with contextlib.redirect_stdout(io.StringIO()):
                patcher.patch_frontend_runtime(assets, "zh-HK")
            self.assertEqual(shared.read_text(encoding="utf-8"), text)


class DynamicLayerRuntimeTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("node"), "Node is required to run the dynamic layer")
    def test_generated_assets_translate_and_reverse_for_all_locales(self):
        catalog = patcher.load_json(ROOT / "resources/frontend-runtime-zh.json")
        EN = next(
            key
            for key in catalog["zh-CN"]["dynamicMessages"]
            if "built-in safety check" in key
        )
        harness = r"""
const fs = require("fs");
const EN = __SOURCE__;
const ZH = __TRANSLATED__;
const LOCALE = process.env.LOCALE;
const expectWindow = __EXPECT_WINDOW__;
const payload = fs.readFileSync(__ASSET__, "utf8");
const store = {"spa:locale": LOCALE};
globalThis.localStorage = {getItem: (key) => (key in store ? store[key] : null)};
globalThis.NodeFilter = {SHOW_TEXT: 4};
globalThis.MutationObserver = class { observe() {} };
const nodes = [];
function makeLeaf(tag, text, skipped) {
  const el = {
    nodeType: 1, tagName: tag.toUpperCase(), isContentEditable: false,
    closest() { return skipped ? {} : null; }, querySelectorAll() { return []; },
    getAttribute() { return null; }, setAttribute() {},
  };
  if (text !== undefined) {
    const node = {nodeType: 3, nodeValue: text, parentElement: el};
    nodes.push(node);
    el.text = node;
  }
  return el;
}
const zh = LOCALE.startsWith("zh");
const body = makeLeaf("body");
const notice = makeLeaf("div", "  " + (zh ? EN : ZH) + " ");
const curly = makeLeaf("div", zh ? EN.replace(/'/g, "’") : EN);
const windowNode = makeLeaf("span", zh ? "500K context window" : "500K " + (__ZH_WINDOW__));
const modelNode = makeLeaf("span", "mythos-magpie-9614455465");
const model1mNode = makeLeaf("span", "mythos-magpie-9614455465[1m]");
const claudeModelNode = makeLeaf("span", "claude-sonnet-5");
const skippedModelNode = makeLeaf("code", "mythos-magpie-9614455465", true);
const skippedCode = makeLeaf("code", zh ? EN : ZH, true);
const skippedMessage = makeLeaf("div", zh ? EN : ZH, true);
globalThis["claude.settings"] = {
  Custom3pSetup: {
    bootstrapStateStore: {
      getStateSync() {
        return {bootstrapBundle: {modelSelectorConfig: [{
          id: "code",
          models: [{id: "mythos-magpie-9614455465", name: "DeepSeek V4.1 Flash · DeepSeek"}],
        }]}};
      },
      onStateChange() {},
    },
  },
};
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
globalThis.setTimeout = () => 1;
globalThis.setInterval = () => 1;
new Function(payload)();
const expectNotice = zh ? ZH : EN;
if (notice.text.nodeValue !== "  " + expectNotice + " ")
  throw new Error("notice not translated: " + JSON.stringify(notice.text.nodeValue));
if (zh && curly.text.nodeValue !== ZH)
  throw new Error("curly apostrophe notice not translated: " + JSON.stringify(curly.text.nodeValue));
if (!zh && curly.text.nodeValue !== EN)
  throw new Error("English notice changed: " + JSON.stringify(curly.text.nodeValue));
if (zh && windowNode.text.nodeValue !== expectWindow)
  throw new Error("context window mismatch: " + windowNode.text.nodeValue);
if (!zh && windowNode.text.nodeValue !== "500K context window")
  throw new Error("context window not reversed: " + windowNode.text.nodeValue);
if (skippedCode.text.nodeValue !== (zh ? EN : ZH))
  throw new Error("code node was changed");
if (skippedMessage.text.nodeValue !== (zh ? EN : ZH))
  throw new Error("message node was changed");
if (modelNode.text.nodeValue !== "DeepSeek V4.1 Flash · DeepSeek")
  throw new Error("model label not mapped: " + JSON.stringify(modelNode.text.nodeValue));
if (model1mNode.text.nodeValue !== "DeepSeek V4.1 Flash · DeepSeek 1M")
  throw new Error("1M model label not mapped: " + JSON.stringify(model1mNode.text.nodeValue));
if (claudeModelNode.text.nodeValue !== "claude-sonnet-5")
  throw new Error("Claude model id was changed: " + JSON.stringify(claudeModelNode.text.nodeValue));
if (skippedModelNode.text.nodeValue !== "mythos-magpie-9614455465")
  throw new Error("skipped model node was changed");
console.log("ok");
"""
        for code, lang, runtime_locale in (
            ("zh-CN", "上下文窗口", "zh-Hans"),
            ("zh-TW", "上下文視窗", "zh-Hant"),
            ("zh-HK", "上下文視窗", "zh-Hant"),
        ):
            translated = catalog[code]["dynamicMessages"][EN]
            script = (
                harness.replace("__SOURCE__", json.dumps(EN, ensure_ascii=False))
                .replace("__TRANSLATED__", json.dumps(translated, ensure_ascii=False))
                .replace("__EXPECT_WINDOW__", json.dumps("500K " + lang, ensure_ascii=False))
                .replace("__ZH_WINDOW__", json.dumps(lang, ensure_ascii=False))
                .replace(
                    "__ASSET__",
                    json.dumps(str(ROOT / "resources" / f"dynamic-{code}.js")),
                )
            )
            for locale in (runtime_locale, "en-US"):
                with self.subTest(code=code, locale=locale):
                    result = subprocess.run(
                        ["node"],
                        input=script,
                        env={**os.environ, "LOCALE": locale},
                        capture_output=True,
                        text=True,
                        encoding="utf-8",
                    )
                    if result.returncode != 0:
                        self.fail((result.stderr or result.stdout)[-2000:])


if __name__ == "__main__":
    unittest.main()
