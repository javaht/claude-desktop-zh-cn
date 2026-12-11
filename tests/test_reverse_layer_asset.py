"""Windows 英文反向还原层资源（resources/reverse-zh-*.js）的生成与漂移检查。"""
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location(
    "linux_patcher", ROOT / "scripts/patch_linux_asar.py"
)
linux_patcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(linux_patcher)

HEADER = (
    "// 自动生成，请勿手改：由 scripts/build_reverse_layer.py 根据 "
    "resources/frontend-hardcoded-{lang}.json 生成。\n"
)


class ReverseLayerAssetTests(unittest.TestCase):
    def test_assets_match_generator(self):
        # Windows 安装器不能运行 Python，只能原样注入预生成资源；词表更新后
        # 忘记重新生成会让英文界面残留中文，因此这里逐地比对生成结果。
        for lang in ("zh-CN", "zh-TW", "zh-HK"):
            payload, mapping, fragments, rules = linux_patcher.build_reverse_payload(lang)
            self.assertGreaterEqual(mapping, 4900, lang)
            self.assertGreaterEqual(fragments, 1700, lang)
            self.assertEqual(rules, 4, lang)

            asset = ROOT / "resources" / f"reverse-{lang}.js"
            self.assertTrue(asset.is_file(), asset)
            expected = (
                linux_patcher.REVERSE_LAYER_BEGIN
                + "\n"
                + HEADER.format(lang=lang)
                + payload
                + linux_patcher.REVERSE_LAYER_END
                + "\n"
            )
            self.assertEqual(
                asset.read_text(encoding="utf-8"),
                expected,
                f"{lang} 反向还原层资源已过期，请运行 scripts/build_reverse_layer.py",
            )

    def test_runtime_guards_are_present(self):
        for lang in ("zh-CN", "zh-TW", "zh-HK"):
            text = (ROOT / "resources" / f"reverse-{lang}.js").read_text(
                encoding="utf-8"
            )
            # 反向层行为必须与 Linux 注入的运行时一致：语言判定以 spa:locale
            # 为准，短片段仅在富文本节点应用，且不触碰会话／项目标题。
            self.assertIn("g.__claudeZhReverseLocaleLayer=1", text)
            self.assertIn('localStorage.getItem("spa:locale")', text)
            self.assertIn("fragmentContext(n.parentElement)", text)
            self.assertIn('data-testid="sidebar-recents"', text)
            self.assertIn("now-detAt<5000", text)


if __name__ == "__main__":
    unittest.main()
