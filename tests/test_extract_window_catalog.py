"""Regression tests for messages collected from a window's JS chunks."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from extract_window_catalog import Source, collect_messages, merge_catalog  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


class WindowCatalogTests(unittest.TestCase):
    def test_collects_both_quote_styles_without_changing_literals(self):
        with tempfile.TemporaryDirectory() as directory:
            resources = Path(directory)
            frontend = resources / "ion-dist"
            frontend.mkdir()
            (frontend / "entry.js").write_text(
                'import{message}from"./settings.js";\n'
                'const label={defaultMessage:"Open \\"settings\\"",id:"label"};',
                encoding="utf-8",
            )
            (frontend / "settings.js").write_text(
                r'''export const message={defaultMessage:'["$defaults", "User\'s rule"]',id:"rules"};''',
                encoding="utf-8",
            )

            self.assertEqual(
                collect_messages(Source(resources), "entry.js"),
                {"label": 'Open "settings"', "rules": '["$defaults", "User\'s rule"]'},
            )

    def test_merge_keeps_legacy_keys_and_syncs_frontend_values(self):
        """旧版本独有窗口键要保留，当前词表有新译文时以词表为准。"""
        merged = merge_catalog(
            {"legacy": "旧译文", "updated": "旧译文", "moved": "旧译文"},
            {"current": "当前译文", "updated": "本轮生成的旧值"},
            {"legacy": "新译文", "updated": "新译文"},
            {"moved": "已并入桌面词库"},
        )
        self.assertEqual(
            merged,
            {"current": "当前译文", "legacy": "新译文", "updated": "新译文"},
        )


class DesktopExtraLegacyTests(unittest.TestCase):
    def test_old_release_keys_are_retained(self):
        """desktop-extra 是增量词表：18.x 仍在使用、当前闭包未覆盖的键不能丢。"""
        legacy = {"ySAk9qhogV", "+6PpsCazwm", "+eKiV5fYXP"}
        for lang in ("CN", "TW", "HK"):
            with self.subTest(lang=lang):
                extra = json.loads(
                    (ROOT / f"resources/desktop-extra-zh-{lang}.json").read_text(encoding="utf-8")
                )
                self.assertLessEqual(legacy, set(extra))
