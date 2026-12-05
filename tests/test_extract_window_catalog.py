"""Regression tests for messages collected from a window's JS chunks."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from extract_window_catalog import Source, collect_messages  # noqa: E402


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
