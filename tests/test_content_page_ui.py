import json
import socket
import subprocess
import threading
import time
from pathlib import Path

import pytest
import uvicorn

from twin.content import MCP_TRANSCRIBE_TASK
from twin.models import ContentRecord, Task

CHROME = Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_until_started(server: uvicorn.Server, timeout: float = 10) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if server.started:
            return
        time.sleep(0.05)
    raise AssertionError("uvicorn did not start")


@pytest.fixture
def seeded_app(settings, monkeypatch):
    monkeypatch.setenv("TWIN_CONTENT_ANALYSIS", "0")
    from twin.main import create_app

    app = create_app(settings)
    task_id = "a" * 32
    artifact_id = app.state.tools.artifacts.write_text(
        task_id, 1, "transcript", "这是一条用来验证内容管理按钮的测试内容。",
    )
    output = {
        "artifacts": {"transcript": artifact_id},
        "content": {
            "source_type": "link",
            "title": "UI 测试内容",
            "detail": "example.com · 链接转写",
            "source_url": "https://example.com",
            "duration_seconds": 0,
        },
    }
    path = app.state.tools.artifacts.path(artifact_id)
    with app.state.tools.session_factory() as session:
        session.add(Task(
            id=task_id, type=MCP_TRANSCRIBE_TASK, status="succeeded", stage="done",
            title="UI 测试内容", attempts=1, input_json="{}",
            output_json=json.dumps(output, ensure_ascii=False),
        ))
        session.add(ContentRecord(
            id=task_id, source_type="link", title="UI 测试内容", detail="example.com · 链接转写",
            source_url="https://example.com", text_artifact_id=artifact_id,
            text_path=str(path), preview="这是一条用来验证内容管理按钮的测试内容。",
            char_count=20,
        ))
        session.commit()
    return app


@pytest.mark.skipif(not CHROME.exists(), reason="Chrome is not installed")
def test_content_page_renders_collection_buttons(seeded_app, tmp_path):
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(
        seeded_app, host="127.0.0.1", port=port, log_level="error", lifespan="on",
    ))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        wait_until_started(server)
        result = subprocess.run(
            [
                str(CHROME), "--headless", "--disable-gpu", "--no-sandbox",
                "--virtual-time-budget=5000", f"--user-data-dir={tmp_path / 'chrome'}",
                "--dump-dom", f"http://127.0.0.1:{port}/content",
            ],
            capture_output=True, text=True, timeout=30,
        )
        assert result.returncode == 0, result.stderr[-2000:]
        dom = result.stdout
        assert "UI 测试内容" in dom
        assert 'title="加入我的创作">☆ 我的创作</button>' in dom
        assert 'title="加入草稿灵感">☆ 草稿灵感</button>' in dom
    finally:
        server.should_exit = True
        thread.join(timeout=5)
