import asyncio
import json

import httpx
from fastapi.testclient import TestClient

from twin.config import Settings
from twin.main import create_app

OWNER = {"Authorization": "Bearer cloud-test"}


class Upstream:
    def __init__(self):
        self.bodies = []

    async def reply(self, request: httpx.Request):
        if request.url.path.endswith("/models"):
            return httpx.Response(200, json={"data": [{"id": "deepseek-flash"}]})
        body = json.loads(await request.aread())
        self.bodies.append(body)
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}],
                                         "usage": {"prompt_tokens": 1, "total_tokens": 1}})


def cloud_client(settings, key="sk-test"):
    settings.gateway_mode = "embedded"
    settings.model_profile = "cloud"
    settings.local_chat_model = settings.cloud_chat_model
    settings.deepseek_api_key = key
    settings.tools_token = "cloud-test"
    app = create_app(settings)
    upstream = Upstream()
    asyncio.run(app.state.model_gateway.client.aclose())
    app.state.model_gateway.client = httpx.AsyncClient(transport=httpx.MockTransport(upstream.reply))
    return TestClient(app, headers=OWNER), upstream


def test_cloud_profile_routes_every_chat_feature_to_the_cloud_model(settings):
    client, upstream = cloud_client(settings)
    with client:
        routes = {route["task_type"]: route["primary_model"] for route in client.get("/api/routes").json()}
        assert routes["clean"] == settings.cloud_chat_model
        assert routes["create"] == settings.cloud_chat_model
        models = {item["id"]: item for item in client.get("/v1/models").json()["data"]}
        assert models[settings.cloud_chat_model]["owned_by"] == "deepseek"
        answer = client.post("/v1/chat/completions", json={
            "model": settings.cloud_chat_model,
            "messages": [{"role": "user", "content": "你好"}],
        })
        assert answer.status_code == 200
    assert upstream.bodies[-1]["model"] == settings.cloud_chat_upstream_model


def test_cloud_profile_keeps_the_local_embedding_model_for_corpus(settings):
    client, _ = cloud_client(settings)
    with client:
        models = {item["id"]: item for item in client.get("/v1/models").json()["data"]}
    assert models[settings.local_embed_model]["owned_by"] == "local"


def test_from_env_reads_model_profile(monkeypatch):
    monkeypatch.setenv("TWIN_MODEL_PROFILE", "cloud")
    monkeypatch.setenv("TWIN_CLOUD_CHAT_MODEL", "deepseek-chat")
    settings = Settings.from_env()
    assert settings.cloud_only is True
    assert settings.local_chat_model == "deepseek-chat"


def test_from_env_rejects_unknown_profile(monkeypatch):
    monkeypatch.setenv("TWIN_MODEL_PROFILE", "hybrid")
    try:
        Settings.from_env()
    except ValueError as exc:
        assert "TWIN_MODEL_PROFILE" in str(exc)
    else:
        raise AssertionError("expected ValueError")
