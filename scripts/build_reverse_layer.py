#!/usr/bin/env python3
"""生成 Windows 英文界面反向还原层资源。

Linux 安装器在安装时用 `patch_linux_asar.build_reverse_payload` 现场生成脚本；
Windows 安装器是纯 PowerShell，无法复用 Python 实现，因此这里预先生成
`resources/reverse-zh-*.js`，由两条 Windows 安装路径原样注入前端 shared-0 chunk。
硬编码词表变化后重新运行本脚本；`tests/test_reverse_layer_asset.py` 会检查漂移。
"""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import patch_linux_asar as patcher  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
HEADER = "// 自动生成，请勿手改：由 scripts/build_reverse_layer.py 根据 resources/frontend-hardcoded-{lang}.json 生成。\n"


def main() -> None:
    for lang in ("zh-CN", "zh-TW", "zh-HK"):
        payload, mapping, fragments, rules = patcher.build_reverse_payload(lang)
        if not payload:
            raise SystemExit(f"{lang}: 未生成反向映射")
        target = ROOT / "resources" / f"reverse-{lang}.js"
        content = (
            patcher.REVERSE_LAYER_BEGIN
            + "\n"
            + HEADER.format(lang=lang)
            + payload
            + patcher.REVERSE_LAYER_END
            + "\n"
        )
        target.write_text(content, encoding="utf-8")
        print(
            f"{target.name}: {mapping} 条，长文片段 {fragments} 条，"
            f"模板规则 {rules} 条"
        )


if __name__ == "__main__":
    main()
