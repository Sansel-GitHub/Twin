import json


def test_health(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


def test_shutdown_releases_local_index(settings):
    from fastapi.testclient import TestClient
    from qdrant_client import QdrantClient

    from twin.main import create_app

    settings.qdrant_enabled = True
    with TestClient(create_app(settings)) as client:
        assert client.get("/healthz").json()["qdrant_enabled"]
    index = QdrantClient(path=str(settings.qdrant_path))
    try:
        assert index.collection_exists("twin_me")
    finally:
        index.close()


def test_default_routes_seeded(client):
    routes = client.get("/api/routes").json()
    task_types = {route["task_type"] for route in routes}
    assert {"embedding", "create", "strategize"} <= task_types


def test_task_lifecycle(client):
    created = client.post(
        "/api/tasks", json={"type": "create", "title": "测试任务"}
    )
    assert created.status_code == 201
    task_id = created.json()["id"]

    running = client.post(
        "/api/tasks/%s/transition" % task_id,
        json={"status": "running", "stage": "draft"},
    )
    assert running.status_code == 200
    assert running.json()["status"] == "running"

    done = client.post(
        "/api/tasks/%s/transition" % task_id,
        json={"status": "succeeded", "output": {"ok": True}},
    )
    assert done.status_code == 200

    invalid = client.post(
        "/api/tasks/%s/transition" % task_id, json={"status": "running"}
    )
    assert invalid.status_code == 409

    listed = client.get("/api/tasks").json()
    assert any(task["id"] == task_id for task in listed)


def test_route_update(client, settings):
    settings.tools_token = "route-test-token"
    assert client.put("/api/routes/create", json={"primary_model": "cloud-x"}).status_code == 403
    updated = client.put(
        "/api/routes/create",
        json={"primary_model": "cloud-x", "fallback_models": ["cloud-y"]},
        headers={"Authorization": "Bearer route-test-token"},
    )
    assert updated.status_code == 200
    fetched = client.get("/api/routes/create").json()
    assert fetched["primary_model"] == "cloud-x"
    assert fetched["fallback_models"] == ["cloud-y"]


def test_feishu_url_verification(client, settings):
    payload = {"type": "url_verification", "challenge": "abc", "token": "callback-token"}
    assert client.post("/feishu/events", json=payload).status_code == 503
    settings.feishu_verification_token = "callback-token"
    assert client.post("/feishu/events", json={**payload, "token": "wrong"}).status_code == 403
    response = client.post("/feishu/events", json=payload)
    assert response.json() == {"challenge": "abc"}


def _feishu_text_payload(message_id: str, text: str) -> dict:
    return {
        "schema": "2.0",
        "header": {"event_type": "im.message.receive_v1", "token": "callback-token"},
        "event": {
            "sender": {"sender_type": "user", "sender_id": {"open_id": "ou_owner"}},
            "message": {
                "message_id": message_id,
                "chat_type": "p2p",
                "message_type": "text",
                "content": json.dumps({"text": text}, ensure_ascii=False),
            },
        },
    }


def test_feishu_plain_text_creates_chat_task(client, settings):
    settings.feishu_verification_token = "callback-token"
    settings.feishu_owner_open_id = "ou_owner"
    payload = _feishu_text_payload("om_chat", "帮我想三个关于品牌的选题")

    response = client.post("/feishu/events", json=payload)
    assert response.status_code == 200
    assert client.post("/feishu/events", json=payload).status_code == 200

    tasks = client.get("/api/tasks").json()
    assert len([task for task in tasks if task["type"] == "feishu.chat"]) == 1
    assert len([task for task in tasks if task["type"] == "ingest"]) == 0


def test_feishu_record_prefix_is_no_longer_a_command(client, settings):
    """#记 已下线：这行文字现在当成普通对话，不再写语料库。"""
    settings.feishu_verification_token = "callback-token"
    settings.feishu_owner_open_id = "ou_owner"
    payload = _feishu_text_payload("om_record", "#记 今天想到一个观点：品牌是信任的容器")

    assert client.post("/feishu/events", json=payload).status_code == 200

    tasks = client.get("/api/tasks").json()
    assert len([task for task in tasks if task["type"] == "ingest"]) == 0
    assert len([task for task in tasks if task["type"] == "feishu.chat"]) == 1


def test_feishu_reset_command_creates_reset_task(client, settings):
    settings.feishu_verification_token = "callback-token"
    settings.feishu_owner_open_id = "ou_owner"
    payload = _feishu_text_payload("om_reset", "/新对话")

    assert client.post("/feishu/events", json=payload).status_code == 200

    tasks = client.get("/api/tasks").json()
    assert len([task for task in tasks if task["type"] == "feishu.chat.reset"]) == 1
    assert len([task for task in tasks if task["type"] == "feishu.chat"]) == 0


def test_feishu_help_command_creates_help_stage(client, settings):
    settings.feishu_verification_token = "callback-token"
    settings.feishu_owner_open_id = "ou_owner"
    payload = _feishu_text_payload("om_help", "/帮助")

    assert client.post("/feishu/events", json=payload).status_code == 200

    tasks = client.get("/api/tasks").json()
    help_tasks = [task for task in tasks if task["type"] == "feishu.chat" and task["stage"] == "help"]
    assert len(help_tasks) == 1
