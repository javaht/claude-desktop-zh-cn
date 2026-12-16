#!/usr/bin/env python3
"""生成 Windows/macOS 运行时动态补译层资源。

Linux 安装器在安装时用 `patch_claude_zh_cn.build_dynamic_payload()` 现场生成脚本；
Windows 安装器是纯 PowerShell，无法复用 Python 实现，因此这里预先生成
`resources/dynamic-zh-*.js`，由两条 Windows 安装路径原样注入前端 shared-0 chunk。
macOS 安装器直接调用同一 Python 函数。修改 `resources/frontend-runtime-zh.json`
的 `dynamicMessages` 后重新运行本脚本；`tests/test_dynamic_layer.py` 会检查漂移。
"""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import patch_claude_zh_cn as patcher  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
HEADER = (
    "// 自动生成，请勿手改：由 scripts/build_dynamic_layer.py 根据 "
    "resources/frontend-runtime-zh.json 的 dynamicMessages 生成。\n"
)


def main() -> None:
    for lang in ("zh-CN", "zh-TW", "zh-HK"):
        payload = patcher.build_dynamic_payload(lang)
        if not payload:
            raise SystemExit(f"{lang}: 未生成动态补译层")
        target = ROOT / "resources" / f"dynamic-{lang}.js"
        target.write_text(HEADER + payload, encoding="utf-8")
        print(f"{target.name}: 运行时文案 {len(patcher.dynamic_messages(lang))} 条")


if __name__ == "__main__":
    main()
