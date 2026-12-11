"""Linux frontend patcher (scripts/patch_linux_asar.py) behaviour."""
import contextlib
import importlib.util
import io
import json
import re
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("linux_patcher", ROOT / "scripts/patch_linux_asar.py")
linux_patcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(linux_patcher)
patcher = linux_patcher.patcher

WHITELIST_JS = f"const a=[{patcher.BASE_LANGUAGE_LIST}];"


def run_patch(*args, **kwargs):
    """Patch with the log output captured.

    The patcher logs in Chinese; printing it would fail on consoles using a
    legacy code page (for example the cp1252 stdout of a Windows CI runner).
    """
    with contextlib.redirect_stdout(io.StringIO()):
        linux_patcher.patch(*args, **kwargs)


def make_frontend(root: Path) -> None:
    assets = root / "assets"
    assets.mkdir(parents=True)
    (assets / "index-abc.js").write_text(WHITELIST_JS, encoding="utf-8")
    (assets / "shared-1.js").write_text(WHITELIST_JS, encoding="utf-8")
    i18n = root / "i18n"
    (i18n / "dynamic").mkdir(parents=True)
    (i18n / "statsig").mkdir()
    (i18n / "en-US.json").write_text(json.dumps({"hello": "Hello", "extra": "Extra"}), encoding="utf-8")
    (i18n / "dynamic" / "en-US.json").write_text(json.dumps({"model": "Model"}), encoding="utf-8")
    (i18n / "statsig" / "en-US.json").write_text(json.dumps({"flag": "Flag"}), encoding="utf-8")
    (root / "index.html").write_text(
        f'<html><head><meta charset="UTF-8"><script>const l={WHITELIST_JS}</script></head></html>',
        encoding="utf-8",
    )


def first_overlay_entry(name: str) -> tuple[str, str]:
    overlay = json.loads((patcher.RESOURCES / name).read_text(encoding="utf-8"))
    key = next(iter(overlay))
    return key, overlay[key]


class LinuxAsarPatcherTests(unittest.TestCase):
    def test_asar_install_and_check_patched(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            resources = tmp / "resources"
            source = tmp / "source"
            resources.mkdir()
            make_frontend(source)
            key, value = first_overlay_entry("frontend-zh-CN.json")
            (source / "i18n" / "en-US.json").write_text(
                json.dumps({key: "Source", "extra": "Extra", "7m+xur1GM0": "File manager"}),
                encoding="utf-8",
            )
            (source / "assets" / "shared-1.js").write_text(
                WHITELIST_JS + 'const labels={gateway:"Gateway"};const provider="gateway";',
                encoding="utf-8",
            )
            patcher.build_asar(source, resources / "ion-dist.asar")

            self.assertFalse(linux_patcher.is_patched(resources))
            output = tmp / "patched.asar"
            run_patch(resources, "zh-CN", output)
            self.assertTrue(output.is_file())

            # Install the patched archive back into the resources layout.
            original = resources / "ion-dist.asar"
            original.write_bytes(output.read_bytes())
            self.assertTrue(linux_patcher.is_patched(resources))

            data = original.read_bytes()
            header_size, _header_string, header = patcher.read_asar_header(data, original)
            paths = {relative for relative, _entry in patcher.walk_asar_entries(header)}
            self.assertIn("i18n/zh-Hans.json", paths)
            self.assertIn("i18n/dynamic/zh-Hans.json", paths)
            self.assertIn("i18n/statsig/zh-Hans.json", paths)
            self.assertNotIn("i18n/zh-CN.json", paths)

            catalog = json.loads(patcher.read_asar_entry(data, header_size, header, "i18n/zh-Hans.json"))
            self.assertEqual(catalog[key], value)
            self.assertEqual(catalog["extra"], "Extra")
            dynamic = json.loads(
                patcher.read_asar_entry(data, header_size, header, "i18n/dynamic/zh-Hans.json")
            )
            self.assertEqual(dynamic, {"model": "Model"})

            script = patcher.read_asar_entry(data, header_size, header, "assets/index-abc.js").decode()
            self.assertIn('"zh-Hans"', script)
            self.assertEqual(script.count('"zh-Hans"'), 1)
            index_html = patcher.read_asar_entry(data, header_size, header, "index.html").decode()
            self.assertIn('"zh-Hans"', index_html)
            self.assertIn(patcher.INDEX_HTML_DEFAULT_LOCALE_START, index_html)
            self.assertEqual(catalog["7m+xur1GM0"], "文件管理器")
            provider_script = patcher.read_asar_entry(data, header_size, header, "assets/shared-1.js").decode()
            self.assertIn('const labels={gateway:"网关"};const provider="gateway";', provider_script)

    def test_js_only_messages_and_frame_shell_are_installed(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            resources = tmp / "resources"
            source = tmp / "source"
            resources.mkdir()
            make_frontend(source)
            (source / "frame-shell.html").write_text(
                '<head><meta name="frame-shell-i18n" data-shipped="en-US,de-DE" '
                'data-catalogs="de-DE:abcd1234"></head>',
                encoding="utf-8",
            )
            patcher.build_asar(source, resources / "ion-dist.asar")

            output = tmp / "patched.asar"
            run_patch(resources, "zh-CN", output)

            data = output.read_bytes()
            header_size, _header_string, header = patcher.read_asar_header(data, output)
            paths = {relative for relative, _entry in patcher.walk_asar_entries(header)}
            self.assertIn("i18n/frame-shell/zh-Hans.json", paths)

            catalog = json.loads(patcher.read_asar_entry(data, header_size, header, "i18n/zh-Hans.json"))
            js_only = json.loads((patcher.RESOURCES / "frontend-js-zh-CN.json").read_text(encoding="utf-8"))
            key = next(iter(js_only))
            self.assertEqual(catalog[key], js_only[key])

            frame = json.loads(
                patcher.read_asar_entry(data, header_size, header, "i18n/frame-shell/zh-Hans.json")
            )
            frame_source = json.loads((patcher.RESOURCES / "frame-shell-zh-CN.json").read_text(encoding="utf-8"))
            self.assertEqual(frame, frame_source)

            html = patcher.read_asar_entry(data, header_size, header, "frame-shell.html").decode()
            shipped = re.search(r'data-shipped="([^"]*)"', html).group(1).split(",")
            catalogs = re.search(r'data-catalogs="([^"]*)"', html).group(1).split(",")
            self.assertIn("zh-Hans", shipped)
            self.assertTrue(any(item.startswith("zh-Hans:") for item in catalogs))

    def test_reverse_layer_covers_ambiguous_templates_and_long_docs(self):
        """英文反向还原层必须能还原同名多源、模板占位符和长文档分段。"""
        mapping, fragments, rules = linux_patcher._reverse_map_for("zh-CN")
        self.assertFalse(set(mapping) & set(fragments))
        self.assertEqual(mapping["退出登录"], "Log out")
        self.assertIn(mapping["编辑配置"], {"Edit Config", "Edit config"})
        self.assertEqual(mapping["测试连接"], "Test connection")
        self.assertEqual(mapping["搜索设置"], "Search settings")
        # 短片段只放在富文本作用域，避免全局命中用户自己的中文标题。
        self.assertEqual(fragments["设置为"], "")
        self.assertEqual(fragments["请同时设置"], "Set")
        # 模板字面量里的真实换行长文、纯标点节点也要能还原。
        self.assertTrue(
            mapping[
                "仅在第三方模式下生效。应用收到此配置后，可能很快开始删除。"
                "已固定的会话也会删除。仅打开旧聊天或 Cowork 任务而没有继续使用，可能无法保留它。"
            ].startswith("Applies only in third-party mode.")
        )
        self.assertEqual(fragments["）。"], ").")
        self.assertEqual(fragments["；"], ";")
        # Markdown 列表项是独立 DOM 节点，去掉列表标记后逐行配对。
        self.assertEqual(
            mapping["正在运行或打开的会话"],
            "a session while it is running or open on screen",
        )
        # 加粗标题与链接文字也是独立文本节点。
        self.assertEqual(fragments["不经过代理："], "Not proxied:")
        self.assertEqual(fragments["网关："], "Gateway:")
        self.assertEqual(fragments["查看相关键"], "See which")
        # 单行但含内联代码的段落也要按代码锚点拆段。
        self.assertEqual(fragments["输出含"], "print JSON with a")
        self.assertIn(
            "。当它未允许任何主机时，Code 无法启动会话。SSH 到",
            fragments,
        )
        provider_pattern, provider_replacement = next(
            (pattern, replacement)
            for pattern, replacement in rules
            if "凭据" in pattern
        )
        self.assertEqual(
            re.sub(
                provider_pattern,
                lambda match: provider_replacement.replace("$1", match.group(1)),
                "GATEWAY 凭据",
            ),
            "GATEWAY credentials",
        )

    def test_reverse_layer_scopes_fragments_and_caches_detection(self):
        """片段映射只在富文本节点生效；语言检测缓存长于 2 秒轮询。"""
        script = linux_patcher._REVERSE_SCRIPT
        self.assertIn("MF=__CLAUDE_ZH_REVERSE_FRAGMENTS__", script)
        self.assertIn("fragmentContext(n.parentElement)", script)
        self.assertIn("now-detAt<5000", script)
        self.assertIn("[data-testid=\"sidebar-recents\"]", script)
        self.assertIn("[data-testid=\"session-title-split\"]", script)
        self.assertIn("p,li,dd,dt,blockquote,td,th,strong,em,a,code,pre", script)

    def test_patch_in_place_uses_staging_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            resources = tmp / "resources"
            resources.mkdir()
            make_frontend(tmp / "source")
            patcher.build_asar(tmp / "source", resources / "ion-dist.asar")

            run_patch(resources, "zh-TW")
            self.assertTrue(linux_patcher.is_patched(resources))
            self.assertFalse((resources / "ion-dist.asar.zh-cn-new").exists())

            data = (resources / "ion-dist.asar").read_bytes()
            _size, _string, header = patcher.read_asar_header(data, resources / "ion-dist.asar")
            paths = {relative for relative, _entry in patcher.walk_asar_entries(header)}
            self.assertIn("i18n/zh-Hant.json", paths)
            self.assertNotIn("i18n/zh-Hans.json", paths)

    def test_directory_layout_is_patched_in_place(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            resources = tmp / "resources"
            work = resources / "ion-dist"
            work.mkdir(parents=True)
            make_frontend(work)

            self.assertFalse(linux_patcher.is_patched(resources))
            run_patch(resources, "zh-CN")
            self.assertTrue(linux_patcher.is_patched(resources))
            self.assertTrue((work / "i18n" / "zh-Hans.json").is_file())
            self.assertIn('"zh-Hans"', (work / "assets" / "index-abc.js").read_text(encoding="utf-8"))

    def test_missing_whitelist_anchor_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            resources = tmp / "resources"
            resources.mkdir()
            source = tmp / "source"
            make_frontend(source)
            (source / "assets" / "index-abc.js").write_text("const a=[];", encoding="utf-8")
            (source / "assets" / "shared-1.js").write_text("// no list", encoding="utf-8")
            patcher.build_asar(source, resources / "ion-dist.asar")

            with self.assertRaises(SystemExit):
                run_patch(resources, "zh-CN", tmp / "out.asar")

    def test_language_mapping(self):
        self.assertEqual(linux_patcher.TARGET_CODES["zh-CN"], "zh-Hans")
        self.assertEqual(linux_patcher.TARGET_CODES["zh-TW"], "zh-Hant")
        self.assertEqual(linux_patcher.TARGET_CODES["zh-HK"], "zh-Hant")

    def test_zh_hk_uses_hong_kong_catalog(self):
        """zh-TW 与 zh-HK 都输出 zh-Hant，但写入的必须是各自词表。"""
        tw = json.loads((patcher.RESOURCES / "frontend-zh-TW.json").read_text(encoding="utf-8"))
        hk = json.loads((patcher.RESOURCES / "frontend-zh-HK.json").read_text(encoding="utf-8"))
        key = next(k for k in tw if k in hk and tw[k] != hk[k])

        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            resources = tmp / "resources"
            resources.mkdir()
            source = tmp / "source"
            make_frontend(source)
            (source / "i18n" / "en-US.json").write_text(
                json.dumps({key: "Source"}), encoding="utf-8"
            )
            patcher.build_asar(source, resources / "ion-dist.asar")

            run_patch(resources, "zh-HK")
            data = (resources / "ion-dist.asar").read_bytes()
            header_size, _string, header = patcher.read_asar_header(data, resources / "ion-dist.asar")
            catalog = json.loads(
                patcher.read_asar_entry(data, header_size, header, "i18n/zh-Hant.json")
            )
            self.assertEqual(catalog[key], hk[key])


class DesktopExtraCatalogTests(unittest.TestCase):
    """独立窗口词库（desktop-extra-*）必须与前端词表逐条一致。"""

    def test_extra_catalogs_match_frontend_and_each_other(self):
        key_sets = {}
        for lang in ("CN", "TW", "HK"):
            extra = json.loads(
                (patcher.RESOURCES / f"desktop-extra-zh-{lang}.json").read_text(encoding="utf-8")
            )
            frontend = json.loads(
                (patcher.RESOURCES / f"frontend-zh-{lang}.json").read_text(encoding="utf-8")
            )
            desktop = json.loads(
                (patcher.RESOURCES / f"desktop-zh-{lang}.json").read_text(encoding="utf-8")
            )
            self.assertTrue(extra, lang)
            self.assertFalse(set(extra) & set(desktop), f"{lang} desktop-extra 与 desktop 重复")
            for key, value in extra.items():
                self.assertEqual(value, frontend.get(key), f"{lang} {key} 与前端词表不一致")
            key_sets[lang] = set(extra)
        self.assertEqual(key_sets["CN"], key_sets["TW"])
        self.assertEqual(key_sets["CN"], key_sets["HK"])


if __name__ == "__main__":
    unittest.main()
