import argparse
import json
from pathlib import Path
from typing import Any

from twin.config import Settings
from twin.tools.registry import CALLERS, ToolError, ToolRegistry, load_manifest


def main() -> None:
    parser = argparse.ArgumentParser(description="在 Mac mini 上管理 Twin 的本地工具")
    commands = parser.add_subparsers(dest="action", required=True)
    check = commands.add_parser("validate", help="校验工具清单和入口文件")
    check.add_argument("directory", type=Path)
    register = commands.add_parser("register", help="登记工具包或安装新版本")
    register.add_argument("directory", type=Path)
    register.add_argument("--enable", action="store_true")
    register.add_argument("--allow", choices=CALLERS, nargs="+")
    commands.add_parser("list", help="查看已注册工具与实际可用状态")
    enable = commands.add_parser("enable", help="启用工具并可设置调用范围")
    enable.add_argument("tool_id")
    enable.add_argument("--allow", choices=CALLERS, nargs="+")
    disable = commands.add_parser("disable", help="停用工具")
    disable.add_argument("tool_id")
    args = parser.parse_args()

    registry = ToolRegistry(Settings.from_env().tools_dir)
    result: Any
    try:
        if args.action == "validate":
            manifest = load_manifest(args.directory)
            result = {"id": manifest.id, "version": manifest.version, "valid": True}
        elif args.action == "register":
            result = registry.install(args.directory, args.enable, tuple(args.allow or CALLERS)).public()
        elif args.action == "list":
            result = registry.list()
        else:
            result = registry.configure(args.tool_id, args.action == "enable", tuple(getattr(args, "allow", None) or ())).public()
    except (ToolError, OSError) as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
