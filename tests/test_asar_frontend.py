"""ASAR frontend support for Claude Desktop 4.29+ (ion-dist.asar)."""
import importlib.util
import json
import plistlib
import struct
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("patcher", ROOT / "scripts/patch_claude_zh_cn.py")
patcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patcher)

NEEDLE = '"en-US","de-DE","fr-FR","ko-KR","ja-JP"'


def make_frontend_source(root: Path, include_en_us: bool = True) -> None:
    assets = root / "assets" / "v1"
    i18n = root / "i18n"
    dynamic = i18n / "dynamic"
    for directory in (assets, dynamic):
        directory.mkdir(parents=True, exist_ok=True)
    (assets / "index-abc.js").write_text(f'const l=[{NEEDLE}];', encoding="utf-8")
    if include_en_us:
        (i18n / "en-US.json").write_text('{"hello":"Hello"}', encoding="utf-8")
    (dynamic / "en-US.json").write_text('{"m":"Model"}', encoding="utf-8")
    (root / "index.html").write_text("<html></html>", encoding="utf-8")


def write_raw_asar(path: Path, header: dict) -> None:
    header_string = json.dumps(header, separators=(",", ":"))
    header_bytes = header_string.encode("utf-8")
    payload_size = patcher.align4(4 + len(header_bytes))
    header_size = 4 + payload_size
    payload = (
        struct.pack("<II", payload_size, len(header_bytes))
        + header_bytes
        + b"\x00" * (payload_size - 4 - len(header_bytes))
    )
    path.write_bytes(struct.pack("<II", 4, header_size) + payload)


class AsarFrontendTests(unittest.TestCase):
    def test_round_trip_preserves_header_and_contents(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            source = tmp / "source"
            make_frontend_source(source)
            archive = tmp / "ion-dist.asar"
            patcher.build_asar(source, archive)

            data = archive.read_bytes()
            header_size, header_string, header = patcher.read_asar_header(data, archive)
            entries = dict(patcher.walk_asar_entries(header))
            self.assertIn("i18n/en-US.json", entries)
            self.assertEqual(
                patcher.read_asar_entry(data, header_size, header, "index.html"),
                b"<html></html>",
            )

            extracted = tmp / "extracted"
            patcher.extract_asar(archive, extracted)
            self.assertEqual(
                (extracted / "assets/v1/index-abc.js").read_text(encoding="utf-8"),
                f'const l=[{NEEDLE}];',
            )

            rebuilt = tmp / "rebuilt.asar"
            patcher.build_asar(extracted, rebuilt)
            rebuilt_data = rebuilt.read_bytes()
            rebuilt_header_size, rebuilt_header_string, rebuilt_header = patcher.read_asar_header(
                rebuilt_data, rebuilt
            )
            self.assertEqual(header_string, rebuilt_header_string)
            self.assertEqual(
                patcher.asar_header_hash(header_string),
                patcher.asar_header_hash(rebuilt_header_string),
            )
            for relative in entries:
                self.assertEqual(
                    patcher.read_asar_entry(data, header_size, header, relative),
                    patcher.read_asar_entry(rebuilt_data, rebuilt_header_size, rebuilt_header, relative),
                    relative,
                )

    def test_extract_rejects_unsafe_paths(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            archive = tmp / "evil.asar"
            write_raw_asar(archive, {"files": {"..": {"size": 1, "offset": "0"}}})
            with self.assertRaises(SystemExit):
                patcher.extract_asar(archive, tmp / "out")

    def test_prepare_and_finalize_frontend_target(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            app = tmp / "Claude.app"
            resources = app / "Contents/Resources"
            resources.mkdir(parents=True)
            source = tmp / "source"
            make_frontend_source(source)
            frontend_asar = resources / "ion-dist.asar"
            patcher.build_asar(source, frontend_asar)

            app_source = tmp / "app-source"
            app_source.mkdir()
            (app_source / "main.js").write_text("// main", encoding="utf-8")
            app_asar = resources / "app.asar"
            patcher.build_asar(app_source, app_asar)

            app_hash = patcher.asar_header_hash(
                patcher.read_asar_header(app_asar.read_bytes(), app_asar)[1]
            )
            frontend_hash = patcher.asar_header_hash(
                patcher.read_asar_header(frontend_asar.read_bytes(), frontend_asar)[1]
            )
            info = {
                "CFBundleIdentifier": "com.example.test",
                "ElectronAsarIntegrity": {
                    "Resources/app.asar": {"algorithm": "SHA256", "hash": app_hash},
                    "Resources/ion-dist.asar": {"algorithm": "SHA256", "hash": frontend_hash},
                },
            }
            (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info, fmt=plistlib.FMT_BINARY))

            self.assertEqual(patcher.get_frontend_bundle_mode(app), "asar")
            target = patcher.prepare_frontend_target(app)
            try:
                self.assertEqual(target["mode"], "asar")
                work = target["work"]
                self.assertTrue((work / "i18n/en-US.json").is_file())
                (work / "i18n/zh-CN.json").write_text('{"hello":"你好"}', encoding="utf-8")
                patcher.finalize_frontend_target(app, target)
            finally:
                patcher.cleanup_frontend_target(target)

            self.assertFalse((resources / "ion-dist").exists())
            self.assertEqual(patcher.read_frontend_entry(app, "i18n/zh-CN.json"), '{"hello":"你好"}'.encode())
            self.assertIsNone(patcher.read_frontend_entry(app, "i18n/missing.json"))

            new_hash = patcher.asar_header_hash(
                patcher.read_asar_header(frontend_asar.read_bytes(), frontend_asar)[1]
            )
            self.assertNotEqual(new_hash, frontend_hash)
            updated = plistlib.loads((app / "Contents/Info.plist").read_bytes())
            self.assertEqual(updated["ElectronAsarIntegrity"]["Resources/ion-dist.asar"]["hash"], new_hash)
            self.assertEqual(updated["ElectronAsarIntegrity"]["Resources/app.asar"]["hash"], app_hash)
            patcher.verify_electron_asar_integrity(app)

    def test_prepare_and_finalize_frontend_target_without_en_us_catalog(self):
        """19.56994+ ships translated catalogs only (no i18n/en-US.json)."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            app = tmp / "Claude.app"
            resources = app / "Contents/Resources"
            resources.mkdir(parents=True)
            source = tmp / "source"
            make_frontend_source(source, include_en_us=False)
            (source / "i18n" / "ja-JP.json").write_text('{"hello":"Hello"}', encoding="utf-8")
            patcher.build_asar(source, resources / "ion-dist.asar")

            app_source = tmp / "app-source"
            app_source.mkdir()
            (app_source / "main.js").write_text("// main", encoding="utf-8")
            patcher.build_asar(app_source, resources / "app.asar")
            info = {"CFBundleIdentifier": "com.example.test"}
            (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info, fmt=plistlib.FMT_BINARY))

            target = patcher.prepare_frontend_target(app)
            try:
                work = target["work"]
                self.assertFalse((work / "i18n/en-US.json").exists())
                (work / "i18n/zh-Hans.json").write_text('{"hello":"你好"}', encoding="utf-8")
                patcher.finalize_frontend_target(app, target)
            finally:
                patcher.cleanup_frontend_target(target)

            self.assertEqual(
                patcher.read_frontend_entry(app, "i18n/zh-Hans.json"),
                '{"hello":"你好"}'.encode(),
            )

    def test_merge_frontend_locale_without_en_us_catalog(self):
        """Without en-US.json the resource pack becomes the target locale catalog."""
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            app = tmp / "Claude.app"
            i18n = app / patcher.FRONTEND_I18N_REL
            i18n.mkdir(parents=True)
            (i18n / "ja-JP.json").write_text('{"hello":"Hello"}', encoding="utf-8")

            pack = json.loads((ROOT / "resources/frontend-zh-CN.json").read_text(encoding="utf-8"))
            key = next(iter(pack))
            patcher.merge_frontend_locale(app, "zh-CN", "zh-Hans")
            merged = json.loads((i18n / "zh-Hans.json").read_text(encoding="utf-8"))
            self.assertEqual(merged[key], pack[key])

    def test_directory_mode_is_untouched(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "Claude.app"
            assets = app / "Contents/Resources/ion-dist/assets/v1"
            assets.mkdir(parents=True)
            (assets / "index-abc.js").write_text(f'const l=[{NEEDLE}];', encoding="utf-8")
            target = patcher.prepare_frontend_target(app)
            self.assertEqual(target["mode"], "directory")
            self.assertFalse((app / "Contents/Resources/ion-dist.asar").exists())

    def test_placeholder_directory_coexists_with_asar(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            app = tmp / "Claude.app"
            resources = app / "Contents/Resources"
            resources.mkdir(parents=True)
            source = tmp / "source"
            make_frontend_source(source)
            patcher.build_asar(source, resources / "ion-dist.asar")
            placeholder = resources / "ion-dist"
            placeholder.mkdir()
            (placeholder / "index.html").write_text("<html>Claude was updated</html>", encoding="utf-8")

            target = patcher.prepare_frontend_target(app)
            try:
                self.assertEqual(target["mode"], "asar")
                self.assertTrue((target["work"] / "assets/v1/index-abc.js").is_file())
            finally:
                patcher.cleanup_frontend_target(target)

    def test_directory_with_js_blocks_asar_layout(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            app = tmp / "Claude.app"
            resources = app / "Contents/Resources"
            resources.mkdir(parents=True)
            source = tmp / "source"
            make_frontend_source(source)
            patcher.build_asar(source, resources / "ion-dist.asar")
            stray = resources / "ion-dist/assets/v1"
            stray.mkdir(parents=True)
            (stray / "index-abc.js").write_text("// stray", encoding="utf-8")

            with self.assertRaises(SystemExit):
                patcher.prepare_frontend_target(app)

    def test_language_whitelist_patches_every_chunk(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            app = tmp / "Claude.app"
            resources = app / "Contents/Resources"
            resources.mkdir(parents=True)
            source = tmp / "source"
            make_frontend_source(source)
            assets = source / "assets/v1"
            language_list = f'{patcher.BASE_LANGUAGE_LIST}];'
            for name in ("shared-123.js", "shared-62.js"):
                (assets / name).write_text(f"const a={language_list}", encoding="utf-8")
            patcher.build_asar(source, resources / "ion-dist.asar")

            target = patcher.prepare_frontend_target(app)
            try:
                patcher.patch_language_whitelist(app, "zh-CN")
                for name in ("shared-123.js", "shared-62.js"):
                    text = (target["work"] / "assets/v1" / name).read_text(encoding="utf-8")
                    self.assertIn('"zh-CN"', text, name)
            finally:
                patcher.cleanup_frontend_target(target)

    def test_missing_bundle_raises(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "Claude.app"
            (app / "Contents/Resources").mkdir(parents=True)
            with self.assertRaises(SystemExit):
                patcher.prepare_frontend_target(app)

    def test_integrity_digest_slot_is_synced_per_slice(self):
        with tempfile.TemporaryDirectory() as tmp:
            app = Path(tmp) / "Claude.app"
            framework = app / patcher.ELECTRON_FRAMEWORK_REL
            framework.parent.mkdir(parents=True)
            sentinel = patcher.INTEGRITY_DIGEST_SENTINEL
            slot = sentinel + bytes([1, 1]) + bytes(32)
            fail_open = sentinel + bytes([0, 0]) + bytes(32)
            framework.write_bytes(b"PAD" + slot + b"MID" + slot + b"OPEN" + fail_open + b"END")

            integrity = {
                "Resources/app.asar": {"algorithm": "SHA256", "hash": "a" * 64},
                "Resources/ion-dist.asar": {"algorithm": "SHA256", "hash": "b" * 64},
            }
            self.assertEqual(patcher.sync_integrity_digest_slot(app, integrity), 2)
            expected = bytes.fromhex(patcher.compute_integrity_dictionary_digest(integrity))
            data = framework.read_bytes()
            self.assertEqual(data.count(expected), 2)
            self.assertEqual(data.count(b"\x00" * 32), 1)  # used=0 slot stays fail-open
            patcher.verify_integrity_digest_slot(app, integrity)

            integrity["Resources/ion-dist.asar"]["hash"] = "c" * 64
            with self.assertRaises(SystemExit):
                patcher.verify_integrity_digest_slot(app, integrity)

    def test_integrity_entry_absent_is_a_noop(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            app = tmp / "Claude.app"
            resources = app / "Contents/Resources"
            resources.mkdir(parents=True)
            source = tmp / "source"
            source.mkdir()
            (source / "a.txt").write_text("a", encoding="utf-8")
            asar = resources / "ion-dist.asar"
            patcher.build_asar(source, asar)
            info = {"ElectronAsarIntegrity": {"Resources/app.asar": {"algorithm": "SHA256", "hash": "0" * 64}}}
            (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info, fmt=plistlib.FMT_BINARY))
            self.assertFalse(patcher.update_electron_asar_integrity(app, "Resources/ion-dist.asar", asar))

    def test_resolve_runtime_locale_prefers_native_bcp47_when_present(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            app = tmp / "Claude.app"
            resources = app / "Contents/Resources"
            resources.mkdir(parents=True)

            # Older app.asar without zh-Hans/zh-Hant -> keeps zh-CN/zh-TW/zh-HK
            old_src = tmp / "old-app"
            (old_src / "resources/i18n").mkdir(parents=True)
            (old_src / "resources/i18n/en-US.json").write_text('{"a":"A"}', encoding="utf-8")
            patcher.build_asar(old_src, resources / "app.asar")
            self.assertEqual(patcher.resolve_runtime_locale(app, "zh-CN"), "zh-CN")
            self.assertEqual(patcher.resolve_runtime_locale(app, "zh-TW"), "zh-TW")

            # Newer app.asar with zh-Hans/zh-Hant -> resolves to zh-Hans/zh-Hant
            new_src = tmp / "new-app"
            (new_src / "resources/i18n").mkdir(parents=True)
            (new_src / "resources/i18n/en-US.json").write_text('{"a":"A"}', encoding="utf-8")
            (new_src / "resources/i18n/zh-Hans.json").write_text('{"a":"甲"}', encoding="utf-8")
            (new_src / "resources/i18n/zh-Hant.json").write_text('{"a":"甲"}', encoding="utf-8")
            patcher.build_asar(new_src, resources / "app.asar")
            self.assertEqual(patcher.resolve_runtime_locale(app, "zh-CN"), "zh-Hans")
            self.assertEqual(patcher.resolve_runtime_locale(app, "zh-TW"), "zh-Hant")
            self.assertEqual(patcher.resolve_runtime_locale(app, "zh-HK"), "zh-Hant")

    def test_patch_frontend_index_html_file_is_idempotent_and_updates_whitelists(self):
        with tempfile.TemporaryDirectory() as tmp:
            index_html = Path(tmp) / "index.html"
            raw = (
                f'<!doctype html><html><head><meta charset="UTF-8">'
                f'<script>var a={patcher.BASE_LANGUAGE_LIST}],b={patcher.BASE_LANGUAGE_LIST}];</script>'
                f'</head><body></body></html>'
            )
            index_html.write_text(raw, encoding="utf-8")

            self.assertTrue(patcher.patch_frontend_index_html_file(index_html, "zh-CN", "zh-Hans"))
            once = index_html.read_text(encoding="utf-8")
            self.assertEqual(once.count(f'{patcher.BASE_LANGUAGE_LIST},"zh-Hans"]'), 2)
            self.assertIn('t="zh-Hans"', once)
            self.assertIn(patcher.INDEX_HTML_DEFAULT_LOCALE_START, once)
            self.assertIn('<meta charset="UTF-8"><script>/*__claudeZhDefaultLocaleStart*/', once)

            # Re-running with same language is a no-op
            self.assertFalse(patcher.patch_frontend_index_html_file(index_html, "zh-CN", "zh-Hans"))

            # Switching language replaces the initializer and whitelists cleanly
            self.assertTrue(patcher.patch_frontend_index_html_file(index_html, "zh-TW", "zh-Hant"))
            switched = index_html.read_text(encoding="utf-8")
            self.assertEqual(switched.count(patcher.INDEX_HTML_DEFAULT_LOCALE_START), 1)
            self.assertEqual(switched.count(f'{patcher.BASE_LANGUAGE_LIST},"zh-Hant"]'), 2)
            self.assertIn('t="zh-Hant"', switched)
            self.assertNotIn(f'{patcher.BASE_LANGUAGE_LIST},"zh-Hans"]', switched)

    def test_patch_desktop_shell_asar_supplements_native_catalog_and_updates_integrity(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            app = tmp / "Claude.app"
            resources = app / "Contents/Resources"
            resources.mkdir(parents=True)

            framework = app / patcher.ELECTRON_FRAMEWORK_REL
            framework.parent.mkdir(parents=True)
            sentinel = patcher.INTEGRITY_DIGEST_SENTINEL
            framework.write_bytes(b"PAD" + sentinel + bytes([1, 1]) + bytes(32) + b"END")

            app_src = tmp / "app-src"
            (app_src / "resources/i18n").mkdir(parents=True)
            (app_src / "node_modules").mkdir(parents=True)
            (app_src / "resources/i18n/en-US.json").write_text(
                json.dumps(
                    {
                        "EfdnINFnIz": "File",
                        "KeepOfficial": "Official",
                        "NPqkiAP6m1": "Remote Control",
                    }
                ),
                encoding="utf-8",
            )
            (app_src / "resources/i18n/zh-Hans.json").write_text(
                json.dumps(
                    {
                        "KeepOfficial": "官方译文",
                        "NPqkiAP6m1": "Remote Control",
                    }
                ),
                encoding="utf-8",
            )
            (app_src / "node_modules/native.node").write_text("native", encoding="utf-8")
            app_asar = resources / "app.asar"
            patcher.build_asar(app_src, app_asar)
            app_unpacked = Path(str(app_asar) + ".unpacked/node_modules")
            app_unpacked.mkdir(parents=True)
            (app_unpacked / "native.node").write_text("native", encoding="utf-8")

            # Mark native.node unpacked in app.asar header
            data = app_asar.read_bytes()
            hs, hstr, hdr = patcher.read_asar_header(data, app_asar)
            hdr["files"]["node_modules"]["files"]["native.node"]["unpacked"] = True
            with app_asar.open("wb") as f:
                f.write(patcher.encode_asar_header(hdr))
                f.write(data[8 + hs :])

            app_hash = patcher.asar_header_hash(
                patcher.read_asar_header(app_asar.read_bytes(), app_asar)[1]
            )
            info = {
                "CFBundleIdentifier": "com.example.test",
                "ElectronAsarIntegrity": {
                    "Resources/app.asar": {"algorithm": "SHA256", "hash": app_hash},
                },
            }
            (app / "Contents/Info.plist").write_bytes(plistlib.dumps(info, fmt=plistlib.FMT_BINARY))
            patcher.sync_integrity_digest_slot(app, info["ElectronAsarIntegrity"])

            self.assertTrue(patcher.patch_desktop_shell_asar(app, "zh-CN", "zh-Hans"))
            patcher.verify_electron_asar_integrity(app)

            patched_data = app_asar.read_bytes()
            p_hs, _p_hstr, p_hdr = patcher.read_asar_header(patched_data, app_asar)
            self.assertTrue(p_hdr["files"]["node_modules"]["files"]["native.node"].get("unpacked"))
            zh_hans = json.loads(
                patcher.read_asar_entry(patched_data, p_hs, p_hdr, "resources/i18n/zh-Hans.json")
            )
            self.assertEqual(zh_hans["KeepOfficial"], "官方译文")
            self.assertEqual(zh_hans["EfdnINFnIz"], "文件")
            # 官方语言包中与英文 base 相同的占位值应被 overlay 中文替换。
            self.assertEqual(zh_hans["NPqkiAP6m1"], "远程控制")

            # 再次应用时没有新的改动，保持幂等。
            self.assertFalse(patcher.patch_desktop_shell_asar(app, "zh-CN", "zh-Hans"))


if __name__ == "__main__":
    unittest.main()
