"""Structural frontend patches must tolerate renamed bundles and bindings."""
import importlib.util
import re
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
assert.equal(claudeZhBootstrapMessage('zh-Hans', 'secret:1pb9r1z', 'Filter your plugins'), '筛选你的插件');
assert.equal(claudeZhBootstrapMessage('zh-Hans', 'secret:1skbg5n', 'By {publisher}'), '发布者：{publisher}');
assert.equal(claudeZhBootstrapMessage('zh-Hans', 'secret:uze0t6', 'Show side panel'), '显示侧面板');
assert.equal(claudeZhBootstrapMessage('zh-Hans', 'secret:1rjgnrv', '{count, plural, one {# new reply} other {# new replies}}'), '{count, plural, one {# 条新回复} other {# 条新回复}}');
assert.equal(claudeZhBootstrapMessage('zh-Hans', 'secret:hkc1yt', 'Auto-compact at'), '自动压缩阈值');
assert.equal(claudeZhBootstrapMessage('zh-Hans', 'secret:yxn71i', 'Lower uses fewer tokens. Claude summarizes older messages sooner.'), '数值越低，消耗的 token 越少。Claude 会更早总结较早的消息。');
assert.equal(claudeZhBootstrapMessage('zh-Hans', 'secret:1bfqde1', 'Auto'), '自动');
assert.equal(claudeZhBootstrapMessage('zh-Hans', 'secret:1be72mz', 'Switch branch'), '切换分支');
assert.equal(claudeZhBootstrapMessage('zh-Hans', 'secret:1al7lyp', 'Asks Claude'), '由 Claude 处理');
assert.equal(claudeZhBootstrapMessage('zh-Hans', 'secret:8i5ffp', 'Switch `{slug}` to the branch `{branch}`.'), '将 `{slug}` 切换到分支 `{branch}`。');
assert.equal(claudeZhBootstrapMessage('zh-Hans', 'secret:f4pn6e', 'Filter, or ? to search'), '筛选，或按 ? 搜索');
assert.equal(claudeZhBootstrapMessage('en-US', id, 'Personal instructions'), 'Personal instructions');
assert.equal(claudeZhBootstrapMessage('zh-Hans', 'secret:unknown', 'Original'), 'Original');
for (const value of [undefined, '', null, {preparsed:true}]) {
    assert.equal(claudeZhBootstrapMessage('zh-Hans', id, value), value);
}
"""
        subprocess.run(["node", "--input-type=module"], input=runtime + assertions, encoding="utf-8", check=True)

    def test_desktop_secret_messages_include_plugin_and_panel_strings(self):
        """插件页、上下文面板与新回复提示的 gated secret 消息三地必须齐全。"""
        catalog = patcher.load_json(ROOT / "resources/frontend-runtime-zh.json")
        key_sets = {
            code: {key for key in messages["desktopMessages"] if key.startswith("secret:")}
            for code, messages in catalog.items()
        }
        self.assertEqual(key_sets["zh-CN"], key_sets["zh-TW"])
        self.assertEqual(key_sets["zh-CN"], key_sets["zh-HK"])
        expected = {
            "zh-CN": {
                "secret:1pb9r1z": "筛选你的插件",
                "secret:1x6fuum": "由你创建的",
                "secret:1skbg5n": "发布者：{publisher}",
                "secret:1t9365p": "其他插件",
                "secret:1thg3j6": "{count, plural, one {本地 MCP 服务器} other {本地 MCP 服务器}}",
                "secret:uze0t6": "显示侧面板",
                "secret:f4pn6e": "筛选，或按 ? 搜索",
                "secret:1rjgnrv": "{count, plural, one {# 条新回复} other {# 条新回复}}",
                "secret:hkc1yt": "自动压缩阈值",
                "secret:yxn71i": "数值越低，消耗的 token 越少。Claude 会更早总结较早的消息。",
                "secret:1bfqde1": "自动",
                "secret:1xc8vsj": "自动（{tokens}）",
                "secret:kx937l": "推荐",
                "secret:z8lhaf": "会立即压缩",
                "secret:4mk6lh": "无法更改自动压缩设置。请重试。",
                "secret:1e4zspj": "本次会话中已提高到 {tokens}，以容纳每次请求都会加载的内容。",
                "secret:1be72mz": "切换分支",
                "secret:1al7lyp": "由 Claude 处理",
                "secret:1c7n2my": "无法加载分支。",
                "secret:8i5ffp": "将 `{slug}` 切换到分支 `{branch}`。",
                "secret:10rmt28": "切换到分支 `{branch}`。",
                "secret:1lm4n1f": "消息框中有草稿时无法切换分支。你可以先发送或清除草稿。",
                "secret:1sa58jb": "无法从此处切换到该分支。你可以在消息框中请 Claude 切换。",
                "secret:1clki9j": "消息框就绪前无法切换分支。请稍后重试。",
            },
            "zh-TW": {
                "secret:1pb9r1z": "篩選你的外掛",
                "secret:1x6fuum": "由你建立的",
                "secret:1t9365p": "其他外掛",
                "secret:uze0t6": "顯示側面板",
                "secret:f4pn6e": "篩選，或按 ? 搜尋",
                "secret:1rjgnrv": "{count, plural, one {# 條新回覆} other {# 條新回覆}}",
                "secret:hkc1yt": "自動壓縮閾值",
                "secret:yxn71i": "數值越低，消耗的 token 越少。Claude 會更早總結較早的訊息。",
                "secret:1bfqde1": "自動",
                "secret:1xc8vsj": "自動（{tokens}）",
                "secret:kx937l": "推薦",
                "secret:z8lhaf": "會立即壓縮",
                "secret:4mk6lh": "無法更改自動壓縮設定。請重試。",
                "secret:1e4zspj": "本次會話中已提高到 {tokens}，以容納每次請求都會載入的內容。",
                "secret:1be72mz": "切換分支",
                "secret:1al7lyp": "由 Claude 處理",
                "secret:1c7n2my": "無法載入分支。",
                "secret:8i5ffp": "將 `{slug}` 切換到分支 `{branch}`。",
                "secret:10rmt28": "切換到分支 `{branch}`。",
                "secret:1lm4n1f": "訊息框中有草稿時無法切換分支。你可以先傳送或清除草稿。",
                "secret:1sa58jb": "無法從此處切換到該分支。你可以在訊息框中請 Claude 切換。",
                "secret:1clki9j": "訊息框就緒前無法切換分支。請稍後重試。",
            },
            "zh-HK": {
                "secret:1pb9r1z": "篩選你的插件",
                "secret:1x6fuum": "由你創建的",
                "secret:1t9365p": "其他插件",
                "secret:uze0t6": "顯示側面板",
                "secret:f4pn6e": "篩選，或按 ? 搜尋",
                "secret:1rjgnrv": "{count, plural, one {# 條新回覆} other {# 條新回覆}}",
                "secret:hkc1yt": "自動壓縮閾值",
                "secret:yxn71i": "數值越低，消耗的 token 越少。Claude 會更早總結較早的消息。",
                "secret:1bfqde1": "自動",
                "secret:1xc8vsj": "自動（{tokens}）",
                "secret:kx937l": "推薦",
                "secret:z8lhaf": "會立即壓縮",
                "secret:4mk6lh": "無法更改自動壓縮設定。請重試。",
                "secret:1e4zspj": "本次會話中已提高到 {tokens}，以容納每次請求都會加載的內容。",
                "secret:1be72mz": "切換分支",
                "secret:1al7lyp": "由 Claude 處理",
                "secret:1c7n2my": "無法加載分支。",
                "secret:8i5ffp": "將 `{slug}` 切換到分支 `{branch}`。",
                "secret:10rmt28": "切換到分支 `{branch}`。",
                "secret:1lm4n1f": "訊息框中有草稿時無法切換分支。你可以先傳送或清除草稿。",
                "secret:1sa58jb": "無法從此處切換到該分支。你可以在訊息框中請 Claude 切換。",
                "secret:1clki9j": "訊息框就緒前無法切換分支。請稍後重試。",
            },
        }
        for code, entries in expected.items():
            for key, value in entries.items():
                self.assertEqual(catalog[code]["desktopMessages"].get(key), value, f"{code} {key}")

    def test_interface_names_and_terminal_cursor_labels(self):
        for lang in ("CN", "TW", "HK"):
            catalog = patcher.load_json(ROOT / "resources" / f"frontend-zh-{lang}.json")
            self.assertEqual(catalog.get("WTrOy36sdu"), "Chat", lang)
            self.assertEqual(catalog.get("zWKH/n/y/g"), "Tasks", lang)
            self.assertEqual(catalog.get("9SUDUxrxDf"), "Code", lang)
            self.assertEqual(
                catalog.get("79P8UWosXQ"),
                "方块" if lang == "CN" else "方塊",
                lang,
            )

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

    def apply_rule(self, name, text):
        rule = next(rule for rule in self.profile["rules"] if rule["name"] == name)
        regex = patcher.compile_frontend_locale_pattern(rule["pattern"])
        hits = list(regex.finditer(text))
        self.assertEqual(len(hits), 1, f"{name} should match exactly once")
        match = hits[0]
        replacement = re.sub(r"@@(\w+)@@", lambda token: match[token[1]], rule["replacement"])
        return text[: match.start()] + replacement + text[match.end() :]

    def test_shared_rules_match_current_bundle_shapes(self):
        """19.99 的 $Q/y4/R_ 消息形态与组件改名后，四条共享规则仍应恰好命中一次。"""
        heading = (
            'function fo(e){let $=J9(38),{state:t,credentials:n,setField:r,fieldErrors:i,'
            'renderRow:a,description:o,action:s,clearedWithProvider:c}=e,l=pT(),'
            'u=t.inference?.provider,d=t.inference?.credential?.kind,'
            'f=N3($,0,d,u,r,e=>{if(e===u)return;r(lh,e);let t=Ht[e]??[],n=O8(e);'
            'n.length>0&&d&&!t.includes(d)&&r(io,n[0])}),p=N1($,4,r,e=>r(io,e)),'
            'm=J3($,6,i,l,u)?K3($,6,i,l,u,i[lh.id]??(u===void 0&&i[io.id]?'
            '$Q(l,"Required","Seanpxav9K"):void 0)):$[9],'
            'h=J1($,10,l)?K1($,10,l,l.formatMessage(lh.meta.title)):$[11],'
            'g=N1($,12,u,0)||($[13]=u===void 0?R_(gZ,'
            '"Choose a provider to configure how members sign in.","ziMrGliL/r"):'
            'y4(gZ,"{provider} settings","6plXhsFGvT",{provider:ur(u)})),_=m!==void 0}'
        )
        self.assertIn(
            '{provider:claudeZhProviderName(l.locale,u,ur(u))})',
            self.apply_rule("provider settings heading", heading),
        )

        picker = (
            'function uZ(e){return typeof e=="string"?hr[e]??String(e):'
            'R_(gZ,"Choose\\u2026","8tJfYE1sr+")}'
            'function QV(e){return gl(UZ,{value:e,icon:gl(L6,{provider:e,size:20}),'
            'description:Vo[e],children:hr[e]},e)}'
        )
        picker_out = self.apply_rule("provider picker", picker)
        self.assertIn(
            'typeof e=="string"?e==="gateway"?gl(claudeZhGatewayLabel,{}):hr[e]??String(e)',
            picker_out,
        )
        self.assertIn(
            'description:Vo[e],children:e==="gateway"?gl(claudeZhGatewayLabel,{}):hr[e]}',
            picker_out,
        )
        self.assertNotIn("claudeZhGatewayLabel()", picker_out)

        dialog = (
            'function cc(e,t){let n;try{n=jQ(En?.bootstrapStateStore?.getStateSync()?.login)}'
            'catch{return}if(!n)return;let r=n.provider==="gateway"?void 0:ur(n.provider)'
            '||void 0,i=t?.trim()||void 0,a=i??e.formatMessage(_S.unnamedInBody);return}'
        )
        self.assertIn(
            'let r=n.provider==="gateway"?void 0:'
            'claudeZhProviderName(e.locale,n.provider,ur(n.provider))||void 0,',
            self.apply_rule("organization dialog", dialog),
        )

        dropdown = (
            'function Cg(e){let $=J9(60),t=e.state,o=pT(),'
            'A=J2($,40,o,t.currentName)?I2($,40,$Q(o,"Select configuration: {name}",'
            '"WXKqGkVhYw",{name:t.currentName}),o,t.currentName):$[42],'
            'j=G1($,43,Se("span","max-w-[180px] truncate",t.currentName)),'
            'P=J1($,50,t)?K1($,50,t,t.entries.map(e=>{'
            'let n=e.id===t.currentId,r=e.id===t.appliedId;return gl(UV,'
            '{checkedRole:"radio",checked:n,onClick:()=>void t.switchTo(e.id),'
            'description:e.provider?`${e.provider}${e.note?` · ${e.note}`:""}`:null,'
            'descriptionLines:1,trailing:r?gl(fX,{variant:"success",'
            'children:R_(gZ,"applied","q47AaW/siS")}):void 0,children:e.name},e.id)})):$[51],'
            'F=N1($,52,P,0)}'
        )
        dropdown_out = self.apply_rule("configuration dropdown", dropdown)
        self.assertIn(
            'description:e.provider?`${claudeZhProfileProvider(o.locale,e.provider)}'
            '${e.note?` · ${e.note}`:""}`:null,',
            dropdown_out,
        )
        self.assertIn('e.id)})):$[51],F=N1($,52,P,0)}', dropdown_out)
        self.assertIn(
            'claudeZhProfileProvider(o.locale,e.provider)',
            self.apply_rule("configuration dropdown", dropdown.replace("$Q(", "fmt(")),
        )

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
