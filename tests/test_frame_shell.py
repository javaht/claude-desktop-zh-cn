"""frame-shell 词表安装：先确认 html 注册锚点，再写出词表并登记摘要。"""
from __future__ import annotations

import hashlib
import importlib.util
import json
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("zh_patcher", ROOT / "scripts/patch_claude_zh_cn.py")
patcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patcher)

SOURCE = ROOT / "resources/frame-shell-zh-CN.json"


class FrameShellInstallTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.frontend = Path(self.tmp.name)
        self.messages = json.loads(SOURCE.read_text(encoding="utf-8"))

    def write_html(self, attrs='data-shipped="en-US" data-catalogs="en-US:deadbeef"'):
        (self.frontend / "frame-shell.html").write_text(
            f'<html><head><meta name="frame-shell-i18n" {attrs}></head></html>',
            encoding="utf-8",
        )

    def test_missing_meta_writes_nothing(self):
        """没有注册锚点时不应留下无人读取的词表文件。"""
        (self.frontend / "frame-shell.html").write_text("<html></html>", encoding="utf-8")
        self.assertEqual(
            patcher.install_frame_shell_locale_in(self.frontend, "zh-CN", "zh-Hans"), 0
        )
        self.assertFalse((self.frontend / "i18n" / "frame-shell" / "zh-Hans.json").exists())

    def test_registers_catalog_and_accepts_resource_alias(self):
        """zh-Hans 这类运行时码要映射到 zh-CN 资源，注册与摘要保持幂等。"""
        self.write_html()
        count = patcher.install_frame_shell_locale_in(self.frontend, "zh-Hans", "zh-Hans")
        self.assertEqual(count, len(self.messages))

        target = self.frontend / "i18n" / "frame-shell" / "zh-Hans.json"
        self.assertEqual(json.loads(target.read_text(encoding="utf-8")), self.messages)
        digest = hashlib.sha256(target.read_bytes()).hexdigest()[:8]

        html = (self.frontend / "frame-shell.html").read_text(encoding="utf-8")
        self.assertIn('data-shipped="en-US,zh-Hans"', html)
        self.assertIn(f"zh-Hans:{digest}", html)
        self.assertIn("en-US:deadbeef", html)

        patcher.install_frame_shell_locale_in(self.frontend, "zh-Hans", "zh-Hans")
        self.assertEqual((self.frontend / "frame-shell.html").read_text(encoding="utf-8"), html)


if __name__ == "__main__":
    unittest.main()
