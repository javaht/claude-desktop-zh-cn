"""回归 #193 / #204 / #205：标识符不走静态汉化，可见文案走 i18n。"""
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("patcher", ROOT / "scripts/patch_claude_zh_cn.py")
patcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patcher)

PROTECTED = {
    "Search", "Add", "Copy", "Check", "Tasks", "Settings", "Command", "Cancel",
    "Sort", "Voice", "Default", "Arguments", "Normal", "All", "Application",
    "Medium", "Motion", "Thinking", "Verbose",
}


class StructuralReplacementTests(unittest.TestCase):
    def test_shared_regression_cases(self):
        cases = json.loads((ROOT / "tests/fixtures/structural-replacements.json").read_text(encoding="utf-8"))
        for case in cases:
            with self.subTest(case=case["name"]):
                actual, _ = patcher.replace_frontend_hardcoded_text(case["text"], case["source"], "测试译文")
                self.assertEqual(actual, case["expected"])

    def test_object_keys_and_switch_labels_are_not_replaced(self):
        unchanged = [
            'const t={"Save As":1};',
            'const t={a:1,"Save As":2};',
            'switch(v){case "Save As":break}',
        ]
        for text in unchanged:
            with self.subTest(text=text):
                self.assertEqual(
                    patcher.replace_frontend_hardcoded_text(text, "Save As", "另存为"),
                    (text, 0),
                )
        # 三元表达式里的可见文案不是对象键，仍应替换。
        text = 'const t=x?"Save As":"Other";'
        self.assertEqual(
            patcher.replace_frontend_hardcoded_text(text, "Save As", "另存为"),
            ('const t=x?"另存为":"Other";', 1),
        )
        # 带引号的词条同样按字面量逐处保护对象键。
        keyed = 'const t={"Save As":1};'
        self.assertEqual(
            patcher.replace_frontend_hardcoded_text(keyed, '"Save As"', '"另存为"'),
            (keyed, 0),
        )

    def test_lookup_and_comparison_operands_are_not_replaced(self):
        unchanged = [
            # 中括号查表：角色词典按英文键取消息描述，替换会让 formatMessage 收到 undefined。
            'const i={Engineering:e(t,{...r["Software Engineer"]})};',
            'const i={Engineering:e(t,{...r.Engineering})};',
            # 与数据值比较：会话标题、表单行标签都用英文原值匹配。
            'const t=x?.title==="Untitled"?void 0:x?.title;',
            'const t=e.find(e=>e.label==="Current limit comes from");',
            'switch(v){case "Theme":break}',
        ]
        for text in unchanged:
            with self.subTest(text=text):
                self.assertEqual(
                    patcher.replace_frontend_hardcoded_text(text, "Software Engineer", "软件工程师"),
                    (text, 0),
                )
                self.assertEqual(
                    patcher.replace_frontend_hardcoded_text(text, "Untitled", "未命名"),
                    (text, 0),
                )
                self.assertEqual(
                    patcher.replace_frontend_hardcoded_text(text, "Current limit comes from", "当前限额来自"),
                    (text, 0),
                )
                self.assertEqual(
                    patcher.replace_frontend_hardcoded_text(text, "Theme", "主题"),
                    (text, 0),
                )
        # 数组字面量里的可见文案仍按原规则替换。
        text = 'const a=["Theme","Other"];'
        self.assertEqual(
            patcher.replace_frontend_hardcoded_text(text, "Theme", "主题"),
            ('const a=["主题","Other"];', 1),
        )

    def test_data_identifier_rules_are_absent(self):
        identifiers = {
            "Software Engineer", "Thai", "Delete marketplace", "Plugins deleted with it",
            "Organization UUID", "Theme", "Applicant domain", "Invite domain",
            "Requester domain", "Beta", "Untitled", "Current limit comes from", "Arabic",
            "Claude for Life Sciences", "Claude for Financial Services", "Claude for Legal",
            "Claude for legal",
        }
        for lang in ("zh-CN", "zh-TW", "zh-HK"):
            rules = patcher.load_frontend_hardcoded_replacements(lang)
            hits = sorted(source for source, _ in rules if source.strip('"') in identifiers)
            with self.subTest(lang=lang):
                self.assertEqual(hits, [])

    def test_release_notes_entries_are_left_untouched(self):
        rules = patcher._prepare_hardcoded_rules([("Continue", "继续")])
        release = (
            'const e=[{surface:"3p",kind:"fix",text:"Fixed Continue"},'
            '{surface:"code",kind:"feat",text:"Continue"}];'
        )
        with tempfile.TemporaryDirectory() as tmp, patch.object(patcher, "_WORKER_RULES", rules):
            bundle = Path(tmp) / "whats-new.js"
            bundle.write_text(release, encoding="utf-8")
            self.assertEqual(patcher._patch_frontend_file(str(bundle)), (False, 0))
            self.assertEqual(bundle.read_text(encoding="utf-8"), release)

            normal = Path(tmp) / "normal.js"
            normal.write_text('const a="Continue";', encoding="utf-8")
            self.assertEqual(patcher._patch_frontend_file(str(normal)), (True, 1))

    def test_compound_default_message_rules_respect_catalog_translations(self):
        source = 'defaultMessage:"Later"'
        target = 'defaultMessage:"稍后"'
        with patch.object(patcher, "_WORKER_TRANSLATED_MESSAGE_IDS", {"abc"}):
            translated = 'defaultMessage:"Later",id:"abc"'
            self.assertEqual(
                patcher.replace_frontend_hardcoded_text(translated, source, target),
                (translated, 0),
            )
            unknown = 'defaultMessage:"Later",id:"def"'
            self.assertEqual(
                patcher.replace_frontend_hardcoded_text(unknown, source, target),
                ('defaultMessage:"稍后",id:"def"', 1),
            )
            bare = 'defaultMessage:"Later"'
            self.assertEqual(
                patcher.replace_frontend_hardcoded_text(bare, source, target),
                ('defaultMessage:"稍后"', 1),
            )

    def test_default_message_fragments_follow_catalog_translations(self):
        with patch.object(patcher, "_WORKER_TRANSLATED_MESSAGE_IDS", {"abc"}):
            text = 'defaultMessage:"Couldn\\u2019t load this list",id:"abc"'
            self.assertEqual(
                patcher.replace_frontend_hardcoded_text(text, "Couldn\\u2019t load", "无法加载"),
                (text, 0),
            )
            other = 'defaultMessage:"Couldn\\u2019t load this list",id:"def"'
            self.assertEqual(
                patcher.replace_frontend_hardcoded_text(other, "Couldn\\u2019t load", "无法加载"),
                ('defaultMessage:"无法加载 this list",id:"def"', 1),
            )

    def test_hardcoded_rules_can_match_text_from_an_earlier_rule(self):
        rules = patcher._prepare_hardcoded_rules([
            ("Original caption", "New caption"),
            ("New caption", "测试译文"),
        ])
        with tempfile.TemporaryDirectory() as tmp, patch.object(patcher, "_WORKER_RULES", rules):
            bundle = Path(tmp) / "test.js"
            bundle.write_text('const caption = "Original caption";', encoding="utf-8")

            self.assertEqual(patcher._patch_frontend_file(str(bundle)), (True, 2))
            self.assertEqual(bundle.read_text(encoding="utf-8"), 'const caption = "测试译文";')

    def test_bare_and_quoted_protected_rules_are_ignored(self):
        for word in sorted(PROTECTED):
            for source in (word, '"' + word + '"'):
                with self.subTest(source=source):
                    text = 'const value="' + word + '"'
                    self.assertEqual(patcher.replace_frontend_hardcoded_text(text, source, "测试译文"), (text, 0))
                    self.assertEqual(patcher._prepare_hardcoded_rules([(source, "测试译文")]), [])

    def test_catalogs_have_no_unsafe_single_word_rules(self):
        for lang in ("zh-CN", "zh-TW", "zh-HK"):
            rules = patcher.load_frontend_hardcoded_replacements(lang)
            unsafe = [source for source, _ in rules if source.strip('"') in PROTECTED]
            with self.subTest(lang=lang):
                self.assertEqual(unsafe, [])

    def test_real_rule_preparation_keeps_visible_phrases(self):
        for lang in ("zh-CN", "zh-TW", "zh-HK"):
            rules = patcher._prepare_hardcoded_rules(patcher.load_frontend_hardcoded_replacements(lang))
            self.assertGreater(len(rules), 100)
            self.assertFalse(any(source.strip('"') in PROTECTED for source, _, _ in rules))
            self.assertTrue(any(" " in source for source, _, _ in rules))

    def test_context_token_format(self):
        profile = patcher.load_json(patcher.RESOURCES / "context-token-format.json")
        for lang in ("zh-CN", "zh-TW", "zh-HK"):
            self.assertTrue(set(map(tuple, profile)).issubset(patcher.load_frontend_hardcoded_replacements(lang)))

        snippets = []
        unrelated = 'intl.formatNumber(tokens,{notation:"compact"})'
        for source, target in profile:
            actual, count = patcher.replace_frontend_hardcoded_text(source, source, target)
            self.assertEqual((actual, count), (target, 1))
            self.assertEqual(patcher.replace_frontend_hardcoded_text(actual, source, target), (actual, 0))
            self.assertEqual(patcher.replace_frontend_hardcoded_text(unrelated, source, target), (unrelated, 0))
            snippets.append(actual)
        subprocess.run(
            ["node", str(ROOT / "tests/test_context_token_format.cjs")],
            input=json.dumps(snippets), encoding="utf-8", check=True,
        )

    def test_native_ui_translations_remain_available(self):
        # IDs verified against Claude Desktop 3.1623.0.0 en-US.json; Motion is also
        # a product identifier, so its accessibility setting uses its own message.
        ids = ["tWVShwh984", "FOW8QxFbvE", "EbK+xUjBAt", "uALpKq2tu/", "AHQWDTo4+e", "ti6aQl5Lr/"]
        for lang in ("zh-CN", "zh-TW", "zh-HK"):
            catalog = json.loads((ROOT / f"resources/frontend-{lang}.json").read_text(encoding="utf-8"))
            for key in ids:
                with self.subTest(lang=lang, key=key):
                    self.assertIn(key, catalog)
                    self.assertRegex(catalog[key], r"[㐀-鿿]")


if __name__ == "__main__":
    unittest.main()
