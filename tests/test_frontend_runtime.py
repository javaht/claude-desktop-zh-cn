"""Structural frontend patches must tolerate renamed bundles and bindings."""
import importlib.util
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("runtime_patcher", ROOT / "scripts/patch_claude_zh_cn.py")
patcher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(patcher)


class FrontendRuntimeTests(unittest.TestCase):
    def setUp(self):
        fixture = ROOT / "tests/fixtures/frontend-locale"
        self.bundles = {file.name: file.read_text(encoding="utf-8") for file in fixture.glob("*.js")}
        self.profile = patcher.load_json(ROOT / "scripts/frontend-locale-patches.json")

    def overlays(self, bundles, language="zh-CN"):
        return patcher.frontend_locale_overlays(bundles, self.profile, language)

    def test_named_hook_export_and_regional_reapplication(self):
        output = self.overlays(self.bundles)
        runtime = patcher.FRONTEND_RUNTIME_FILE
        model = "model-menu-renamed.js"
        self.assertEqual(set(output), {model, runtime})
        self.assertIn('import {localeBridge as claudeZhUpstreamLocale} from "./locale-adapter.js";', output[model])
        self.assertIn('description=visible?claudeZhModelDescription(option.description,claudeZhModelLocale):void 0', output[model])
        updated = {**self.bundles, **output}
        self.assertEqual(self.overlays(updated), {})
        hong_kong = self.overlays(updated, "zh-HK")
        self.assertEqual(set(hong_kong), {runtime})
        self.assertIn('"gateway": "\\u7db2\\u95dc"', hong_kong[runtime])

    @unittest.skipUnless(shutil.which("node"), "Node is required to run the frontend runtime")
    def test_locale_switch_and_bootstrap_availability(self):
        runtime = self.overlays(self.bundles)[patcher.FRONTEND_RUNTIME_FILE]
        assertions = """
import assert from 'node:assert/strict';
const provider = 'gateway';
const model = ' 1.5 M CONTEXT WINDOW  ';
assert.equal(claudeZhProviderName('zh-Hans', provider, '旧译名'), '网关');
assert.equal(claudeZhProviderName('en-US', provider, '旧译名'), 'Gateway');
assert.equal(claudeZhProviderName('en-US', 'bedrock', 'Bedrock'), 'Bedrock');
assert.equal(claudeZhProfileProvider('zh-Hans', provider), '网关');
assert.equal(claudeZhProfileProvider('en-US', provider), provider);
assert.equal(claudeZhDeploymentName('zh-Hans', 'Custom Gateway', provider, () => 'Gateway'), 'Custom Gateway');
assert.equal(claudeZhModelDescription(model, 'zh-Hans'), ' 1.5 M 上下文窗口  ');
assert.equal(claudeZhModelDescription(model, 'en-US'), model);
assert.equal(claudeZhModelDescription('Custom 500K context window', 'zh-Hans'), 'Custom 500K context window');
const id = 'secret:18dg44a';
assert.equal(claudeZhBootstrapMessage('zh-Hans', id, 'Personal instructions'), '个人指令');
assert.equal(claudeZhBootstrapMessage('en-US', id, 'Personal instructions'), 'Personal instructions');
assert.equal(claudeZhBootstrapMessage('zh-Hans', 'secret:unknown', 'Original'), 'Original');
for (const value of [undefined, '', null, {preparsed:true}]) {
    assert.equal(claudeZhBootstrapMessage('zh-Hans', id, value), value);
}
"""
        subprocess.run(["node", "--input-type=module"], input=runtime + assertions, encoding="utf-8", check=True)

    def test_windows_config_help_rule_matches_both_message_shapes(self):
        """Windows 配置帮助替换要同时匹配 18.x 的 id: 写法和 19.x 的第三参数写法。"""
        rule = next(r for r in self.profile["windowsRules"] if r["anchor"] == "fhfSHcFtZ1")
        regex = patcher.compile_frontend_locale_pattern(rule["pattern"])
        head = (
            "function ub(e){let $=J9(12),{help:t,onClose:n,className:r}=e,i=pT(),"
            "a=`relative rounded-e-md ${JQ().note}`,"
        )
        tail = ',c=G1($,5,gl(lT,{markdown:t.text,className:"x"}))'
        old = head + (
            'o=J1($,0,i)?K1($,0,i,$Q(i,"Close details",'
            '{defaultMessage:"Close details",id:"fhfSHcFtZ1"})):$[1]'
        ) + tail
        new = head + 'o=J1($,0,i)?K1($,0,i,$Q(i,"Close details","fhfSHcFtZ1")):$[1]' + tail
        for text in (old, new):
            with self.subTest(shape="id-key" if "id:" in text else "third-arg"):
                hits = list(regex.finditer(text))
                self.assertEqual(len(hits), 1)
                self.assertEqual(hits[0]["help"], "t")
                self.assertEqual(hits[0]["intl"], "i")

    def test_missing_or_ambiguous_model_or_hook_keeps_original(self):
        model = "model-menu-renamed.js"
        hook = "locale-adapter.js"
        self.assertEqual(self.overlays({model: self.bundles[model]}), {})
        for changes in (
            {model: self.bundles[model].replace('"data-model-id"', '"data-other-id"')},
            {model: self.bundles[model] * 2},
            {hook: self.bundles[hook].replace("export{", "const exports={")},
        ):
            with self.subTest(changes=tuple(changes)):
                self.assertEqual(self.overlays({**self.bundles, **changes}), {})
