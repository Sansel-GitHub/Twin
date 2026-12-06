import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(shutil.which("node") is None, reason="node 不可用")
def test_admin_js_behaves_in_a_real_http_round_trip():
    result = subprocess.run(
        ["node", "--test", str(ROOT / "tests" / "js" / "admin.test.cjs")],
        capture_output=True, text=True, timeout=120,
    )
    assert result.returncode == 0, result.stdout + result.stderr
