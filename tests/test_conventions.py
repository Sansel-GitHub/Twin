import importlib.util
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

spec = importlib.util.spec_from_file_location(
    "check_conventions", ROOT / "scripts" / "check_conventions.py"
)
conventions = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = conventions
spec.loader.exec_module(conventions)


def test_repo_satisfies_every_convention():
    violations = conventions.check_repo(ROOT)
    assert [violation.render(ROOT) for violation in violations] == []


@pytest.mark.parametrize("line", ["    # ---------- 扫描 ----------", "  // ---- 会话列表 ----"])
def test_divider_comments_are_rejected(line):
    found = conventions.check_comment_style("twin/x.py", line + "\n")
    assert [violation.rule for violation in found] == ["divider-comment"]


def test_comments_that_explain_why_are_allowed():
    text = "    # 不设退回前几条的兜底：宁可承认没有判断，也不能拿不相干的判断充数。\n"
    assert conventions.check_comment_style("twin/x.py", text) == []


def test_page_without_the_shared_script_is_rejected():
    found = conventions.check_page("twin/static/x.html", "<script>const a = 1;</script>")
    assert "shared-script" in [violation.rule for violation in found]


def test_page_reimplementing_a_shared_helper_is_rejected():
    page = (
        conventions.SHARED_SCRIPT
        + """
<script>
  const node = (tag, className, text) => tag;
  function requestJSON(path) { return fetch(path); }
</script>
"""
    )
    found = conventions.check_page("twin/static/x.html", page)
    rules = [violation.rule for violation in found]
    assert rules.count("duplicate-helper") == 2
    assert set(rules) <= {"duplicate-helper", "bare-fetch"}


def test_bare_fetch_is_rejected_except_in_chat():
    page = conventions.SHARED_SCRIPT + "\n<script>\n  await fetch('/api/x');\n</script>\n"
    assert [violation.rule for violation in conventions.check_page("twin/static/x.html", page)] == ["bare-fetch"]
    assert conventions.check_page("twin/static/chat.html", page) == []
