def test_health(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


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


def test_route_update(client):
    updated = client.put(
        "/api/routes/create",
        json={"primary_model": "cloud-x", "fallback_models": ["cloud-y"]},
    )
    assert updated.status_code == 200
    fetched = client.get("/api/routes/create").json()
    assert fetched["primary_model"] == "cloud-x"
    assert fetched["fallback_models"] == ["cloud-y"]


def test_feishu_url_verification(client):
    response = client.post(
        "/feishu/events", json={"type": "url_verification", "challenge": "abc"}
    )
    assert response.json() == {"challenge": "abc"}


def test_feishu_message_creates_task(client):
    payload = {
        "schema": "2.0",
        "header": {"event_type": "im.message.receive_v1"},
        "event": {
            "message": {
                "message_type": "text",
                "content": '{"text": "今天想到一个观点：品牌是信任的容器"}',
            }
        },
    }
    response = client.post("/feishu/events", json=payload)
    assert response.status_code == 200

    tasks = client.get("/api/tasks").json()
    assert any(task["type"] == "ingest" for task in tasks)
