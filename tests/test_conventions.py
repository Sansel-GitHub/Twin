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


def test_service_layer_cannot_import_http_or_feishu_adapters():
    found = conventions.check_import_boundaries("twin/content.py", "from twin.feishu.inbox import LINK_TASK\n")
    assert [violation.rule for violation in found] == ["layer-boundary"]
    assert conventions.check_import_boundaries("twin/api/x.py", "from twin.feishu.client import y\n") == []
    assert conventions.check_import_boundaries("twin/feishu/workflow.py", "from twin.content import y\n") == []
    assert conventions.check_import_boundaries("twin/main.py", "from twin.feishu.client import y\n") == []


def test_module_map_must_cover_every_top_level_module(tmp_path):
    (tmp_path / "twin").mkdir()
    (tmp_path / "twin" / "alpha.py").write_text("")
    (tmp_path / "twin" / "beta.py").write_text("")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "modules.yaml").write_text("modules:\n  - id: alpha\n")
    found = conventions.check_module_map(tmp_path)
    assert [violation.rule for violation in found] == ["module-map"]
    assert "beta" in found[0].message


def test_repo_check_actually_applies_the_boundary_rule(tmp_path):
    (tmp_path / "twin" / "static").mkdir(parents=True)
    (tmp_path / "twin" / "domain.py").write_text("from twin.feishu.client import x\n", encoding="utf-8")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "modules.yaml").write_text("modules:\n  - id: domain\n", encoding="utf-8")
    (tmp_path / "tests").mkdir()
    found = conventions.check_repo(tmp_path)
    assert "layer-boundary" in [violation.rule for violation in found]


def test_broad_exception_cannot_be_silently_swallowed():
    silent = "try:\n    work()\nexcept Exception as exc:\n    pass\n"
    assert [v.rule for v in conventions.check_silent_exception("twin/x.py", silent)] == ["silent-exception"]

    logged = "try:\n    work()\nexcept Exception as exc:\n    logger.warning('failed: %s', exc)\n"
    assert conventions.check_silent_exception("twin/x.py", logged) == []

    narrow = "try:\n    import optional\nexcept ImportError:\n    pass\n"
    assert conventions.check_silent_exception("twin/x.py", narrow) == []
