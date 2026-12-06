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
        return f"{Path(self.path).relative_to(root)}:{self.line}  [{self.rule}] {self.message}"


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
        if kind == "page":
            found.extend(check_page(str(path), text))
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
