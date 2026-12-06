import json
import time

import pytest

from twin.content import MCP_TRANSCRIBE_TASK
from twin.models import Task

AUTH = {"Authorization": "Bearer test-tools-token"}


def wait_for(client, path, predicate, timeout=10):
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


def publish_content(app, task_id, text="这是一条测试内容，用来验证我的创作。"):
    artifact_id = app.state.tools.artifacts.write_text(task_id, 1, "transcript", text)
    output = {
        "artifacts": {"transcript": artifact_id},
        "content": {
            "source_type": "link",
            "title": "测试视频",
            "detail": "b23.tv · 2 秒 · 链接转写",
            "source_url": "https://example.com/video",
            "duration_seconds": 2,
        },
    }
    with app.state.tools.session_factory() as session:
        session.add(Task(id=task_id, type=MCP_TRANSCRIBE_TASK, status="succeeded", stage="done",
                         title="测试视频", attempts=1,
                         input_json=json.dumps({"source_type": "link", "source": "https://example.com/video",
                                                "server": "infomcp"}, ensure_ascii=False),
                         output_json=json.dumps(output, ensure_ascii=False)))
        session.commit()


@pytest.fixture
def creation_client(client, settings):
    settings.tools_token = "test-tools-token"
    client.headers.update(AUTH)
    return client


def test_tag_metrics_and_creation_summary(creation_client, settings):
    client = creation_client
    app = client.app
    publish_content(app, "e" * 32)
    item = wait_for(client, "/api/content", lambda rows: bool(rows))[0]
    assert item["creation"] is None

    tagged = client.post(f"/api/content/{item['id']}/tags", json={"tag": "我的创作"})
    assert tagged.status_code == 200
    assert tagged.json()["creation"]["is_creation"] is True
    assert item["id"] not in [row["id"] for row in client.get("/api/content").json()]
    assert item["id"] in [row["id"] for row in client.get("/api/content?include_creation=true").json()]

    metrics = client.put(f"/api/content/{item['id']}/metrics", json={
        "views": 1000, "likes": 50, "favorites": 10, "comments": 5,
        "published_at": "2026-12-01T00:00:00Z",
    })
    assert metrics.status_code == 200
    creation = metrics.json()["creation"]
    assert creation["views"] == 1000
    assert creation["engagement_rate"] == 0.065

    listed = client.get("/api/collections/creation").json()
    assert listed["summary"] == {
        "count": 1, "views": 1000, "likes": 50, "favorites": 10,
        "comments": 5, "engagement_rate": 0.065,
    }
    assert listed["items"][0]["id"] == item["id"]
    assert listed["items"][0]["creation"]["published_at"] == "2026-12-01T00:00:00Z"

    removed = client.delete(f"/api/content/{item['id']}/tags/我的创作")
    assert removed.status_code == 200
    assert client.get("/api/collections/creation").json()["items"] == []
    assert item["id"] in [row["id"] for row in client.get("/api/content").json()]

    readded = client.post(f"/api/content/{item['id']}/tags", json={"tag": "我的创作"})
    assert readded.status_code == 200
    assert readded.json()["creation"]["views"] == 1000


def test_invalid_tag_and_metric_are_rejected(creation_client):
    client = creation_client
    app = client.app
    publish_content(app, "f" * 32, text="第二条测试内容。")
    item = wait_for(client, "/api/content", lambda rows: bool(rows))[0]
    assert client.post(f"/api/content/{item['id']}/tags", json={"tag": ""}).status_code == 422
    assert client.put(f"/api/content/{item['id']}/metrics", json={"views": -1}).status_code == 422
    assert client.post("/api/content/" + "0" * 32 + "/tags", json={"tag": "我的创作"}).status_code == 404


def test_creation_and_draft_share_one_collection_layer(creation_client):
    client = creation_client
    app = client.app
    publish_content(app, "1" * 32, text="一个还没成稿的想法：讲讲为什么广告买不到信任。")
    item = wait_for(client, "/api/content", lambda rows: bool(rows))[0]

    configs = client.get("/api/collections").json()
    assert [entry["key"] for entry in configs] == ["creation", "draft"]
    assert configs[0]["metrics"] is True
    assert configs[1]["metrics"] is False

    draft = client.post(f"/api/content/{item['id']}/collections/draft")
    assert draft.status_code == 200
    payload = draft.json()
    assert payload["collections"] == ["draft"]
    assert payload["creation"]["is_creation"] is False
    assert "草稿灵感" in payload["creation"]["tags"]
    assert item["id"] not in [row["id"] for row in client.get("/api/content").json()]
    assert item["id"] in [row["id"] for row in client.get("/api/content?collection=draft").json()]

    draft_list = client.get("/api/collections/draft").json()
    assert draft_list["collection"]["key"] == "draft"
    assert draft_list["summary"] == {"count": 1}
    assert draft_list["items"][0]["id"] == item["id"]

    both = client.post(f"/api/content/{item['id']}/collections/creation")
    assert both.status_code == 200
    assert both.json()["collections"] == ["creation", "draft"]
    assert item["id"] in [row["id"] for row in client.get("/api/content?collection=creation").json()]
    assert item["id"] in [row["id"] for row in client.get("/api/content?include_creation=true").json()]
    assert item["id"] in [row["id"] for row in client.get("/api/collections/creation").json()["items"]]

    removed = client.delete(f"/api/content/{item['id']}/collections/draft")
    assert removed.status_code == 200
    assert removed.json()["collections"] == ["creation"]

    back = client.delete(f"/api/content/{item['id']}/collections/creation")
    assert back.status_code == 200
    assert back.json()["collections"] == []
    assert item["id"] in [row["id"] for row in client.get("/api/content").json()]


def test_unknown_collection_is_rejected(creation_client):
    client = creation_client
    app = client.app
    publish_content(app, "2" * 32)
    item = wait_for(client, "/api/content", lambda rows: bool(rows))[0]
    assert client.get("/api/collections/nope").status_code == 422
    assert client.post(f"/api/content/{item['id']}/collections/nope").status_code == 422
