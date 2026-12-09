"""机械约束检查。

这些规则存在的目的只有一个：让"第二套做法"在提交前就失败，而不是依赖审查者记得。
每条规则都必须能被 `tests/test_conventions.py` 里的正反样例证明真的会报错。

用法：python scripts/check_conventions.py [repo_root]
"""

from __future__ import annotations

import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, List

# 横线分隔式注释：只是重复下一行函数已经表达的分组，不携带任何"为什么"。
DIVIDER = re.compile(r"^\s*(?:#|//)\s*[-=_*]{3,}")

# 共享前端入口，页面必须引用；页面内不允许再定义这些函数体。
SHARED_SCRIPT = '<script src="/static/admin.js"></script>'
SHARED_HELPERS = (
    "node", "element",
    "request", "requestJSON", "requestText", "requestAny", "jsonRequest", "fetchJson",
)
HELPER_DEFINITION = re.compile(
    r"^\s*(?:async\s+)?function\s+(?P<name>%s)\s*\(" % "|".join(SHARED_HELPERS)
)
HELPER_ASSIGNMENT = re.compile(
    r"^\s*const\s+(?P<name>%s)\s*=\s*(?:async\s*)?\(" % "|".join(SHARED_HELPERS)
)

# 只有聊天页例外：SSE 流式响应与附件上传不走 JSON 约定。
BARE_FETCH_ALLOWED = {"chat.html"}


@dataclass(frozen=True)
class Violation:
    path: str
    line: int
    rule: str
    message: str

    def render(self, root: Path) -> str:
        path = Path(self.path)
        try:
            shown = path.relative_to(root)
        except ValueError:
            shown = path
        return f"{shown}:{self.line}  [{self.rule}] {self.message}"


def check_comment_style(path: str, text: str) -> List[Violation]:
    found = []
    for number, line in enumerate(text.splitlines(), start=1):
        if DIVIDER.match(line):
            found.append(Violation(path, number, "divider-comment",
                                   "分隔线注释不携带信息；分组交给函数名，注释只写为什么必须这样做"))
    return found


def check_page(path: str, text: str) -> List[Violation]:
    name = Path(path).name
    found = []
    if SHARED_SCRIPT not in text:
        found.append(Violation(path, 1, "shared-script",
                               f"管理页必须引用 {SHARED_SCRIPT}"))
    for number, line in enumerate(text.splitlines(), start=1):
        match = HELPER_DEFINITION.match(line) or HELPER_ASSIGNMENT.match(line)
        if match:
            found.append(Violation(path, number, "duplicate-helper",
                                   f"{match.group('name')}() 已有共享实现，从 Admin 取用"))
        if "fetch(" in line and name not in BARE_FETCH_ALLOWED:
            found.append(Violation(path, number, "bare-fetch",
                                   "请求必须走 Admin.request/requestJSON/requestText"))
    return found


ADAPTER_PREFIX = re.compile(r"\s*from\s+(twin\.(?:api|feishu)[\w.]*)\s+import")
MODULE_ENTRY = re.compile(r"^\s*-?\s*entry:\s*(twin/[\w./]+)", re.MULTILINE)
MODULE_ID = re.compile(r"^\s*-?\s*id:\s*([a-z_]+)\s*$", re.MULTILINE)
BROAD_EXCEPT = re.compile(r"^\s*except\s*(?:Exception\s*)?(?:as\s+\w+\s*)?:")
SILENT_BODY = {"pass", "continue"}


def check_import_boundaries(path: str, text: str) -> List[Violation]:
    """领域与服务层不能反向依赖 HTTP 或飞书适配器。

    这种反向依赖会让改一个入口牵动核心业务，也让服务层无法脱离飞书单独测试。
    组合根 twin/main.py 允许装配适配器，api/ 与 feishu/ 自身可以互相引用。
    """
    normalized = path.replace("\\", "/")
    if not normalized.startswith("twin/") or normalized.startswith(("twin/api/", "twin/feishu/")):
        return []
    if normalized == "twin/main.py":
        return []
    found = []
    for number, line in enumerate(text.splitlines(), start=1):
        match = ADAPTER_PREFIX.match(line)
        if match:
            found.append(Violation(path, number, "layer-boundary",
                                   f"服务层不能 import {match.group(1)}；共享常量放进中性模块"))
    return found


def check_silent_exception(path: str, text: str) -> List[Violation]:
    """宽泛异常只 pass/continue 等于把问题藏起来，后来者只能猜为什么失败。

    具体异常（如 ImportError、ValueError）允许直接跳过；要吞掉一切异常，就必须留日志
    或转成用户可见的错误。
    """
    found = []
    lines = text.splitlines()
    for number, line in enumerate(lines, start=1):
        if not BROAD_EXCEPT.match(line):
            continue
        for follow in lines[number:]:
            stripped = follow.strip()
            if not stripped or stripped.startswith("#"):
                continue
            if stripped in SILENT_BODY:
                found.append(Violation(path, number, "silent-exception",
                                       "宽泛异常不能只 pass/continue；记录日志或转成用户可见错误"))
            break
    return found


def check_module_map(root: Path) -> List[Violation]:
    """每个顶层模块都必须在 docs/modules.yaml 里登记。

    这张表是给维护者和 Agent 看的模块地图；没有检查约束时它会必然漂移。
    """
    manifest = root / "docs" / "modules.yaml"
    if not manifest.is_file():
        return []
    text = manifest.read_text(encoding="utf-8")
    ids = set(MODULE_ID.findall(text))
    entries = {entry.rstrip("/") for entry in MODULE_ENTRY.findall(text)}
    names = [path.stem for path in sorted((root / "twin").glob("*.py")) if path.stem != "__init__"]
    names += [path.name for path in sorted((root / "twin").iterdir())
              if path.is_dir() and (path / "__init__.py").is_file()]
    found = []
    for name in names:
        if name in ids:
            continue
        if f"twin/{name}" in entries or f"twin/{name}.py" in entries:
            continue
        found.append(Violation("docs/modules.yaml", 1, "module-map",
                               f"缺少模块 {name} 的条目；模块地图必须覆盖 twin/ 下每个顶层模块"))
    return found


def iter_sources(root: Path) -> Iterable[tuple[str, Path]]:
    for folder in ("twin", "tests"):
        for path in sorted((root / folder).rglob("*.py")):
            yield "python", path
    for path in sorted((root / "twin" / "static").glob("*.html")):
        yield "page", path


def check_repo(root: Path) -> List[Violation]:
    found: List[Violation] = []
    for kind, path in iter_sources(root):
        if "site-packages" in path.parts or "__pycache__" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        found.extend(check_comment_style(str(path), text))
        found.extend(check_import_boundaries(str(path.relative_to(root)), text))
        found.extend(check_silent_exception(str(path.relative_to(root)), text))
        if kind == "page":
            found.extend(check_page(str(path), text))
    found.extend(check_module_map(root))
    return found


def main(argv: List[str]) -> int:
    root = Path(argv[1]).resolve() if len(argv) > 1 else Path(__file__).resolve().parents[1]
    violations = check_repo(root)
    for violation in violations:
        print(violation.render(root))
    print(f"{len(violations)} violation(s)")
    return 1 if violations else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
