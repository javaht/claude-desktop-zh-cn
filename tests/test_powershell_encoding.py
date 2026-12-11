"""Windows PowerShell 5.1 按系统 ANSI 代码页读取无 BOM 的脚本。

含非 ASCII 字面量的 .ps1 必须带 UTF-8 BOM，否则 5.1 下中文会变成乱码，
中文正则、字符串比较和写出的词表都会失效（PowerShell 7 默认 UTF-8，
本地与 Linux CI 发现不了）。这里做一次静态检查。
"""
from __future__ import annotations

import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BOM = b"\xef\xbb\xbf"
SUFFIXES = {".ps1", ".psm1", ".psd1"}


class PowerShellEncodingTests(unittest.TestCase):
    def test_non_ascii_scripts_have_utf8_bom(self):
        offenders = []
        for base in (ROOT / "scripts", ROOT / "tests"):
            for path in sorted(base.rglob("*")):
                if path.suffix.lower() not in SUFFIXES or not path.is_file():
                    continue
                data = path.read_bytes()
                if any(byte > 0x7F for byte in data) and not data.startswith(BOM):
                    offenders.append(str(path.relative_to(ROOT)))
        self.assertEqual(
            offenders,
            [],
            "含非 ASCII 的 PowerShell 脚本必须保存为带 BOM 的 UTF-8",
        )
