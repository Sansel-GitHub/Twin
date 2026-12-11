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


def test_default_routes_seeded(authenticated):
    routes = authenticated.get("/api/routes").json()
    models = {route["task_type"]: route["primary_model"] for route in routes}
    assert {"embedding", "create"} <= set(models)
    assert not {"strategize", "maintain"} & set(models)
    assert models["create"] == models["clean"], "默认统一走本地模型，云端要在管理页显式选"


def test_retired_features_are_removed(settings):
    """升级前登记的参谋、维护接口，启动后从管理页消失。"""
    from fastapi.testclient import TestClient

    from twin.main import create_app
    from twin.models import GatewayFeature, ModelRoute

    app = create_app(settings)
    with app.state.sessions() as session:
        session.add(ModelRoute(task_type="strategize", primary_model="cloud-chat"))
        session.add(ModelRoute(task_type="maintain", primary_model="cloud-chat"))
        session.add(GatewayFeature(slug="strategize", label="参谋", kind="chat"))
        session.commit()

    settings.tools_token = "test-tools-token"
    with TestClient(app, headers={"Authorization": "Bearer test-tools-token"}) as client:
        slugs = {item["slug"] for item in client.get("/api/features").json()}
    assert not {"strategize", "maintain"} & slugs
    assert {"embedding", "create"} <= slugs


def test_task_lifecycle(authenticated):
    client = authenticated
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
    assert client.put("/api/routes/create", json={"primary_model": "cloud-x"},
                      headers={"Authorization": ""}).status_code == 403
    auth = {"Authorization": "Bearer route-test-token"}
    updated = client.put(
        "/api/routes/create",
        json={"primary_model": "cloud-x", "fallback_models": ["cloud-y"]},
        headers=auth,
    )
    assert updated.status_code == 200
    fetched = client.get("/api/routes/create", headers=auth).json()
    assert fetched["primary_model"] == "cloud-x"
    assert fetched["fallback_models"] == ["cloud-y"]


def _deliver(app, payload: dict) -> None:
    from twin.feishu.inbox import receive_message

    with app.state.sessions() as session:
        receive_message(session, payload, "ou_owner", "cli_test")


def _feishu_text_payload(message_id: str, text: str) -> dict:
    return {
        "schema": "2.0",
        "header": {"event_type": "im.message.receive_v1", "app_id": "cli_test"},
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


def test_feishu_plain_text_creates_chat_task(authenticated, settings):
    client = authenticated
    settings.feishu_owner_open_id = "ou_owner"
    payload = _feishu_text_payload("om_chat", "帮我想三个关于品牌的选题")

    _deliver(client.app, payload)
    _deliver(client.app, payload)

    tasks = authenticated.get("/api/tasks").json()
    assert len([task for task in tasks if task["type"] == "feishu.chat"]) == 1
    assert len([task for task in tasks if task["type"] == "ingest"]) == 0


def test_feishu_record_prefix_is_no_longer_a_command(authenticated, settings):
    client = authenticated
    """#记 已下线：这行文字现在当成普通对话，不再写语料库。"""
    settings.feishu_owner_open_id = "ou_owner"
    payload = _feishu_text_payload("om_record", "#记 今天想到一个观点：品牌是信任的容器")

    _deliver(client.app, payload)

    tasks = authenticated.get("/api/tasks").json()
    assert len([task for task in tasks if task["type"] == "ingest"]) == 0
    assert len([task for task in tasks if task["type"] == "feishu.chat"]) == 1


def test_feishu_reset_command_creates_reset_task(authenticated, settings):
    client = authenticated
    settings.feishu_owner_open_id = "ou_owner"
    payload = _feishu_text_payload("om_reset", "/新对话")

    _deliver(client.app, payload)

    tasks = authenticated.get("/api/tasks").json()
    assert len([task for task in tasks if task["type"] == "feishu.chat.reset"]) == 1
    assert len([task for task in tasks if task["type"] == "feishu.chat"]) == 0


def test_feishu_help_command_creates_help_stage(authenticated, settings):
    client = authenticated
    settings.feishu_owner_open_id = "ou_owner"
    payload = _feishu_text_payload("om_help", "/帮助")

    _deliver(client.app, payload)

    tasks = authenticated.get("/api/tasks").json()
    help_tasks = [task for task in tasks if task["type"] == "feishu.chat" and task["stage"] == "help"]
    assert len(help_tasks) == 1
