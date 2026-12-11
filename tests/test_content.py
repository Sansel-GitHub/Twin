import json
import shutil
import sys
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from twin.models import Task
from twin.task_types import MCP_TRANSCRIBE_TASK

AUTH = {"Authorization": "Bearer test-tools-token"}
ROOT = Path(__file__).resolve().parents[1]


class FakeSkillGateway:
    """按 system prompt 分派：内容拆解与草稿拆解是两套判断方法，返回不同的形状。"""

    def __init__(self):
        self.calls = 0
        self.draft_calls = 0

    async def chat(self, model, messages, **kwargs):
        system = messages[0]["content"]
        if "选题策划" in system:
            self.draft_calls += 1
            return {"choices": [{"message": {"content": json.dumps(DRAFT_OUTPUT, ensure_ascii=False)},
                                 "finish_reason": "stop"}]}
        self.calls += 1
        assert "流量操盘手" in system
        analysis = {
            "score": 87,
            "verdict": "真实经历撑起的反常识钩子",
            "summary": "测试总评",
            "hook": {"text": "我投一万广告只卖一万", "type": "结果反差", "why": "具体数字制造信息差"},
            "strengths": [{"point": "真实经历", "evidence": "我投一万广告只卖一万", "traffic": "容易共鸣"}],
            "audience": "中小企业老板",
            "angles": ["广告预算怎么花"],
            "risks": ["开头略长"],
        }
        return {"choices": [{"message": {"content": json.dumps(analysis, ensure_ascii=False)},
                             "finish_reason": "stop"}]}


DRAFT_OUTPUT = {
    "summary": "测试：真正值钱的是那笔广告账。",
    "sparks": [{
        "point": "广告买不来信任",
        "evidence": "我投一万广告只卖一万",
        "why_worth": "具体数字撑起反常识",
        "angle": "把投放账单摊开讲",
    }],
    "creation": {
        "title": "投一万广告只卖一万",
        "hook": "我投了一万块广告，收回一万。",
        "outline": [{"section": "先给账单", "purpose": "用结果抓人"},
                    {"section": "解释信任", "purpose": "给出真正原因"}],
        "opening": "我投了一万块广告，收回一万。这不是失败，是买了个教训。",
    },
}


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
    settings.skills_dir = tmp_path / "skills"
    for skill in ("content.traffic", "draft.spark"):
        shutil.copytree(ROOT / "skills" / skill, settings.skills_dir / skill)
    app = create_app(settings)
    app.state.skills.runner.model_gateway = None
    app.state.skills.runner.gateway = FakeSkillGateway()
    return app


TEXT = "[0.10 - 1.00] 我投一万广告只卖一万。\n[1.00 - 2.00] 后来发现广告复制不了信任。\n"


def publish_mcp_content(app, client, task_id, *, text=TEXT, source_type="recording"):
    upload = client.post("/api/artifacts?filename=audio.txt", content=b"fake audio")
    assert upload.status_code == 201
    media_id = upload.json()["artifact_id"]
    slot = "text" if source_type == "image" else "transcript"
    artifact_id = app.state.artifacts.write_text(task_id, 1, slot, text)
    content = {
        "source_type": source_type,
        "title": "测试录音.m4a" if source_type != "image" else "图片",
        "detail": "测试录音.m4a · 2 秒 · 录音转写",
        "source_url": "",
        "duration_seconds": 2,
    }
    output = {"artifacts": {slot: artifact_id}, "content": content}
    payload = {"source_type": source_type, "source": media_id, "server": "infomcp"}
    with app.state.sessions() as session:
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
        assert item["analysis"]["model"] == "local-chat"
        assert item["analysis"]["skill"] == "content.traffic"
        assert item["analysis"]["skill_version"] == "1.0.0"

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


@pytest.mark.skipif(sys.platform != "darwin", reason="在 Finder 里打开文件夹只在 macOS 有意义")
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
        upload_folder = app.state.artifacts.uploads / media_id
        assert folder.is_dir() and upload_folder.is_dir()
        with app.state.sessions() as session:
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
        with app.state.sessions() as session:
            assert session.get(Task, item["id"]) is None
            for task_id in task_ids:
                assert session.get(Task, task_id) is None


def test_content_waits_for_skill_then_analyzes(content_app):
    app = content_app
    manifest_path = app.state.settings.skills_dir / "content.traffic" / "skill.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["enabled"] = False
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
    with TestClient(app, headers=AUTH) as client:
        publish_mcp_content(app, client, "d" * 32)
        rows = wait_for(
            client, "/api/content",
            lambda items: items and items[0]["analysis"]["status"] == "pending"
            and "未就绪" in (items[0]["analysis"]["error"] or ""),
        )
        assert rows[0]["preview"].startswith("我投一万广告只卖一万")
        assert rows[0]["analysis"]["result"] is None

        manifest["enabled"] = True
        manifest_path.write_text(json.dumps(manifest, ensure_ascii=False), encoding="utf-8")
        rows = wait_for(client, "/api/content",
                        lambda items: items[0]["analysis"]["status"] == "succeeded")
        assert rows[0]["analysis"]["result"]["score"] == 87


def test_draft_tag_starts_spark_analysis(content_app):
    app = content_app
    with TestClient(app, headers=AUTH) as client:
        publish_mcp_content(app, client, "b" * 32)
        item = wait_for(client, "/api/content",
                        lambda rows: rows and rows[0]["analysis"]["status"] == "succeeded")[0]
        assert client.get("/api/drafts").json()["drafts"] == {}

        tagged = client.post(f"/api/content/{item['id']}/collections/draft")
        assert tagged.status_code == 200
        assert "draft" in tagged.json()["collections"]

        drafts = wait_for(client, "/api/drafts", lambda data: data["drafts"]
                          .get(item["id"], {}).get("status") == "succeeded")
        draft = drafts["drafts"][item["id"]]
        assert draft["skill"] == "draft.spark"
        assert draft["skill_version"] == "1.0.1"
        assert draft["result"]["creation"]["title"] == "投一万广告只卖一万"
        assert draft["result"]["sparks"][0]["evidence"] == "我投一万广告只卖一万"
        assert app.state.skills.runner.gateway.draft_calls == 1

        single = client.get(f"/api/content/{item['id']}/draft")
        assert single.status_code == 200
        assert single.json()["status"] == "succeeded"


def test_draft_analysis_only_starts_for_the_draft_tag(content_app):
    app = content_app
    with TestClient(app, headers=AUTH) as client:
        publish_mcp_content(app, client, "c" * 32)
        item = wait_for(client, "/api/content",
                        lambda rows: rows and rows[0]["analysis"]["status"] == "succeeded")[0]
        client.post(f"/api/content/{item['id']}/collections/creation")
        time.sleep(0.6)
        assert client.get("/api/drafts").json()["drafts"] == {}
        assert app.state.skills.runner.gateway.draft_calls == 0
        assert client.get(f"/api/content/{item['id']}/draft").status_code == 404


def test_draft_rerun_is_explicit_and_deletes_with_content(content_app):
    app = content_app
    with TestClient(app, headers=AUTH) as client:
        publish_mcp_content(app, client, "e" * 32)
        item = wait_for(client, "/api/content",
                        lambda rows: rows and rows[0]["analysis"]["status"] == "succeeded")[0]
        client.post(f"/api/content/{item['id']}/collections/draft")
        first = wait_for(client, "/api/drafts", lambda data: data["drafts"]
                         .get(item["id"], {}).get("status") == "succeeded")["drafts"][item["id"]]
        assert first["attempts"] == 1

        # 标签再来一次不该重复消耗模型
        client.post(f"/api/content/{item['id']}/collections/draft")
        time.sleep(0.6)
        assert client.get(f"/api/content/{item['id']}/draft").json()["attempts"] == 1
        assert app.state.skills.runner.gateway.draft_calls == 1

        # 手动重跑才允许再跑一次
        rerun = client.post(f"/api/content/{item['id']}/draft/analyze")
        assert rerun.status_code == 202
        second = wait_for(client, "/api/drafts", lambda data: data["drafts"]
                          .get(item["id"], {}).get("status") == "succeeded"
                          and data["drafts"][item["id"]]["attempts"] == 2)["drafts"][item["id"]]
        assert second["result"]["creation"]["title"] == "投一万广告只卖一万"
        assert app.state.skills.runner.gateway.draft_calls == 2

        assert client.delete(f"/api/content/{item['id']}").status_code == 200
        assert client.get("/api/drafts").json()["drafts"] == {}
