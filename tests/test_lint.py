import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_python_sources_satisfy_ruff():
    result = subprocess.run(
        [sys.executable, "-m", "ruff", "check", "."],
        cwd=ROOT, capture_output=True, text=True, timeout=180,
    )
    if result.returncode != 0 and "No module named ruff" in (result.stderr or ""):
        pytest.fail("缺少 ruff：pip install -r requirements-dev.txt")
    assert result.returncode == 0, result.stdout + result.stderr
