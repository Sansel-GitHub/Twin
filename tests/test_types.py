import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def test_python_sources_satisfy_mypy():
    result = subprocess.run(
        [sys.executable, "-m", "mypy"],
        cwd=ROOT, capture_output=True, text=True, timeout=300,
    )
    if result.returncode != 0 and "No module named mypy" in (result.stderr or ""):
        pytest.fail("缺少 mypy：pip install -r requirements-dev.txt")
    assert result.returncode == 0, result.stdout + result.stderr
