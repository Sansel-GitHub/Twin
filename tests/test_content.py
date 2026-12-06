import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from twin.content import MCP_TRANSCRIBE_TASK
from twin.models import Task
from twin.tools.registry import ToolRegistry

AUTH = {"Authorization": "Bearer test-tools-token"}


def package(tmp_path, name, manifest, script):
    directory = tmp_path / name
    directory.mkdir()
    (directory / "tool.json").write_text(json.dumps(manifest, ensure_ascii=False))
    (directory / "run.py").write_text(script)
    return directory


def wait_for(client, path, predicate, timeout=12):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        response = client.get(path)
        assert response.status_code == 200
        last = response.json()
        if predicate(last):
            return last
        time.sleep(0.08)
    pytest.fail(f"{path} did not reach expected state: {last}")


@pytest.fixture
def content_app(settings, tmp_path):
    from twin.main import create_app

    settings.tools_token = "test-tools-token"
    app = create_app(settings)
    registry = ToolRegistry(settings.tools_dir)
    analyzer = package(
        tmp_path, "analysis", {
            "schema_version": 1, "id": "content.analyze", "version": "1.0.0",
            "name": "Test analyzer", "description": "fixture",
            "entrypoint": "run.py", "file_inputs": ["text"],
            "input_schema": {"type": "object", "properties": {
                "max_chars": {"type": "integer"},
                "title": {"type": "string"},
                "source_url": {"type": "string"},
            }, "additionalProperties": False},
            "output_schema": {
                "type": "object",
                "required": ["score", "verdict", "summary", "hook", "strengths",
                             "audience", "angles", "risks", "model", "char_count"],
            },
        },
        """
import json, sys
from pathlib import Path
request = json.load(sys.stdin)
text = Path(request['files']['text']).read_text(encoding='utf-8')
analysis = {
    'score': 87, 'verdict': '真实经历撑起的反常识钩子', 'summary': '测试总评',
    'hook': {'text': '我投一万广告只卖一万', 'type': '结果反差', 'why': '具体数字制造信息差'},
    'strengths': [{'point': '真实经历', 'evidence': '投一万广告只卖一万', 'traffic': '容易共鸣'}],
    'audience': '中小企业老板', 'angles': ['广告预算怎么花'],
    'risks': ['开头略长'], 'model': 'test-qwen', 'char_count': len(text),
}
Path(request['output_dir'], 'analysis.json').write_text(json.dumps(analysis, ensure_ascii=False), encoding='utf-8')
print(json.dumps({'output': analysis, 'artifacts': {'analysis': 'analysis.json'}}))
""")
    registry.install(analyzer, True, ("workflow",))
    return app


TEXT = "[0.10 - 1.00] 我投一万广告只卖一万。\n[1.00 - 2.00] 后来发现广告复制不了信任。\n"


def publish_mcp_content(app, client, task_id, *, text=TEXT, source_type="recording"):
    upload = client.post("/api/tools/artifacts?filename=audio.txt", content=b"fake audio")
    assert upload.status_code == 201
    media_id = upload.json()["artifact_id"]
    slot = "text" if source_type == "image" else "transcript"
    artifact_id = app.state.tools.artifacts.write_text(task_id, 1, slot, text)
    content = {
        "source_type": source_type,
        "title": "测试录音.m4a" if source_type != "image" else "图片",
        "detail": "测试录音.m4a · 2 秒 · 录音转写",
        "source_url": "",
        "duration_seconds": 2,
    }
    output = {"artifacts": {slot: artifact_id}, "content": content}
    payload = {"source_type": source_type, "source": media_id, "server": "infomcp"}
    with app.state.tools.session_factory() as session:
        session.add(Task(id=task_id, type=MCP_TRANSCRIBE_TASK, status="succeeded", stage="done",
                         title=content["title"], attempts=1,
                         input_json=json.dumps(payload, ensure_ascii=False),
                         output_json=json.dumps(output, ensure_ascii=False)))
        session.commit()
    return media_id


def test_content_page_replaces_feishu_inbox(content_app):
    with TestClient(content_app, headers=AUTH) as client:
        page = client.get("/content")
        assert page.status_code == 200
        assert "内容管理" in page.text and "分析结果" in page.text
        redirect = client.get("/feishu/inbox", follow_redirects=False)
        assert redirect.status_code == 307
        assert redirect.headers["location"] == "/content"
        assert "转写任务" in client.get("/feishu/tasks").text


def test_mcp_text_is_discovered_and_analyzed(content_app):
    app = content_app
    with TestClient(app, headers=AUTH) as client:
        publish_mcp_content(app, client, "a" * 32)
        items = wait_for(client, "/api/content",
                         lambda rows: rows and rows[0]["analysis"]["status"] == "succeeded")
        assert len(items) == 1
        item = items[0]
        assert item["source_type"] == "recording"
        assert item["char_count"] > 20
        assert item["preview"].startswith("我投一万广告只卖一万")
        assert item["folder"].endswith("transcript")
        assert item["analysis"]["result"]["score"] == 87
        assert item["analysis"]["model"] == "test-qwen"

        text = client.get(f"/api/content/{item['id']}/text")
        assert text.status_code == 200
        assert "广告复制不了信任" in text.text

        detail = client.get(f"/api/content/{item['id']}")
        assert detail.status_code == 200
        assert detail.json()["title"] == item["title"]
        assert detail.json()["analysis"]["result"]["score"] == 87

        requeued = client.post(f"/api/content/{item['id']}/analyze")
        assert requeued.status_code == 202
        assert requeued.json()["analysis"]["status"] == "pending"
        wait_for(client, "/api/content",
                 lambda rows: rows[0]["analysis"]["status"] == "succeeded")


def test_reveal_opens_the_artifact_folder(content_app, monkeypatch):
    calls = []
    monkeypatch.setattr("twin.content.subprocess.run", lambda args, **kwargs: calls.append(args))
    app = content_app
    with TestClient(app, headers=AUTH) as client:
        publish_mcp_content(app, client, "b" * 32)
        items = wait_for(client, "/api/content", lambda rows: bool(rows))
        item = items[0]
        assert client.post(f"/api/content/{item['id']}/reveal?folder=true").status_code == 200
        assert client.post(f"/api/content/{item['id']}/reveal").status_code == 200
    assert calls[0][0] == "open" and calls[0][1] == item["folder"]
    assert calls[1][:2] == ["open", "-R"]


def test_delete_removes_files_records_and_tasks(content_app):
    app = content_app
    with TestClient(app, headers=AUTH) as client:
        media_id = publish_mcp_content(app, client, "c" * 32)
        items = wait_for(client, "/api/content",
                         lambda rows: rows and rows[0]["analysis"]["status"] == "succeeded")
        item = items[0]
        folder = Path(item["folder"])
        upload_folder = app.state.tools.artifacts.uploads / media_id
        assert folder.is_dir() and upload_folder.is_dir()
        with app.state.tools.session_factory() as session:
            task_ids = [task.id for task in session.scalars(select(Task)).all()]
        assert item["id"] in task_ids and len(task_ids) == 2

        response = client.delete(f"/api/content/{item['id']}")
        assert response.status_code == 200
        payload = response.json()
        assert payload["deleted"] is True
        assert payload["records"] == 3
        assert len(payload["files"]) == 3
        assert client.get("/api/content").json() == []
        assert client.get(f"/api/content/{item['id']}/text").status_code == 404
        assert not folder.exists() and not upload_folder.exists()
        with app.state.tools.session_factory() as session:
            assert session.get(Task, item["id"]) is None
            for task_id in task_ids:
                assert session.get(Task, task_id) is None


def test_content_appears_before_analysis_finishes(content_app):
    app = content_app
    registry = app.state.tools.registry
    registry.configure("content.analyze", False, ("workflow",))
    with TestClient(app, headers=AUTH) as client:
        publish_mcp_content(app, client, "d" * 32)
        rows = wait_for(client, "/api/content",
                        lambda items: items and items[0]["analysis"]["status"] == "pending")
        assert rows[0]["preview"].startswith("我投一万广告只卖一万")
        assert rows[0]["analysis"]["result"] is None
        assert "未启用" in rows[0]["analysis"]["error"]

        registry.configure("content.analyze", True, ("workflow",))
        rows = wait_for(client, "/api/content",
                        lambda items: items[0]["analysis"]["status"] == "succeeded")
        assert rows[0]["analysis"]["result"]["score"] == 87
