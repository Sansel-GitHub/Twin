import asyncio
import json

import httpx
import pytest
from fastapi.testclient import TestClient

OWNER = {"Authorization": "Bearer gateway-test"}


class Upstream:
    def __init__(self):
        self.offline = False
        self.forwarded = []

    async def reply(self, request: httpx.Request):
        cloud = request.url.host == "api.deepseek.com"
        if cloud:
            assert request.headers["Authorization"] == "Bearer test-provider-secret"
        elif request.url.host == "provider.example":
            assert request.headers["Authorization"] == "Bearer local-test-key"
        else:
            assert "Authorization" not in request.headers
        if self.offline and not cloud:
            raise httpx.ConnectError("upstream down", request=request)
        if request.url.path.endswith("/models"):
            names = ["real-cloud", "another-cloud"] if cloud else ["real-chat:latest", "bge-test:latest"]
            return httpx.Response(200, json={"data": [{"id": name} for name in names]})
        body = json.loads(await request.aread())
        self.forwarded.append((request.url.path, body))
        if request.url.path.endswith("/embeddings"):
            assert not cloud
            return httpx.Response(200, json={"data": [{"embedding": [0.25, 0.75], "index": 0}],
                                             "usage": {"prompt_tokens": 3, "total_tokens": 3}})
        assert request.url.path.endswith("/chat/completions")
        if body.get("stream"):
            return httpx.Response(200, headers={"content-type": "text/event-stream"},
                                  content=b'data: {"choices":[{"delta":{"content":"OK"}}]}\n\ndata: [DONE]\n\n')
        return httpx.Response(200, json={"choices": [{"message": {"content": "OK"}}],
                                         "usage": {"prompt_tokens": 5, "completion_tokens": 1, "total_tokens": 6}})


@pytest.fixture
def embedded(settings):
    from twin.main import create_app

    settings.gateway_mode = "embedded"
    settings.tools_token = "gateway-test"
    settings.deepseek_api_key = "test-provider-secret"
    settings.local_chat_upstream_model = "real-chat"
    settings.local_embed_upstream_model = "bge-test"
    settings.cloud_chat_upstream_model = "real-cloud"
    app = create_app(settings)
    upstream = Upstream()
    asyncio.run(app.state.model_gateway.client.aclose())
    app.state.model_gateway.client = httpx.AsyncClient(transport=httpx.MockTransport(upstream.reply))
    with TestClient(app, headers=OWNER) as client:
        yield client, upstream


def test_dashboard_gateway_discovery_and_persisted_route_test(embedded):
    client, upstream = embedded
    assert "管理后台" in client.get("/").text
    assert client.get("/v1/models", headers={"Authorization": ""}).status_code == 403
    status = client.get("/api/gateway/status?refresh=true").json()
    assert status["endpoint"] == "/v1"
    assert {provider["status"] for provider in status["providers"]} == {"ready"}
    models = {item["id"]: item for item in client.get("/v1/models").json()["data"]}
    assert models["local-chat"]["available"] is True
    assert models["deepseek/another-cloud"]["upstream_model"] == "another-cloud"
    assert "test-provider-secret" not in json.dumps(status)
    assert not upstream.forwarded

    saved = client.put("/api/routes/create", json={"primary_model": "deepseek/another-cloud"})
    assert saved.status_code == 200
    tried = client.post("/api/gateway/test/create")
    assert tried.status_code == 200 and tried.json()["text"] == "OK"
    assert upstream.forwarded[0][1]["model"] == "another-cloud"
    assert upstream.forwarded[0][1]["thinking"] == {"type": "disabled"}
    usage = client.get("/api/gateway/usage").json()
    assert usage[0]["operation"] == "chat" and usage[0]["total_tokens"] == 6
    assert not {"prompt", "messages", "response"} & usage[0].keys()


def test_embeddings_internal_client_chat_stream_and_capabilities(embedded):
    client, upstream = embedded
    result = client.post("/api/gateway/test/embedding")
    assert result.status_code == 200 and result.json()["dimensions"] == 2
    assert upstream.forwarded[0][1]["model"] == "bge-test"
    rejected = client.post("/v1/embeddings", json={"model": "cloud-chat", "input": "sample"})
    assert rejected.status_code == 400
    result = client.post("/v1/chat/completions", json={"model": "local-chat", "stream": True,
                                                    "messages": [{"role": "user", "content": "sample"}],
                                                    "tools": [{"type": "function", "function": {"name": "demo"}}]})
    assert result.status_code == 200 and "data: [DONE]" in result.text
    assert upstream.forwarded[-1][1]["tools"][0]["function"]["name"] == "demo"
    assert client.get("/api/gateway/usage").json()[0]["operation"] == "chat.stream"


def test_unavailable_local_provider_keeps_gateway_and_other_provider_available(embedded):
    client, upstream = embedded
    upstream.offline = True
    status = client.get("/api/gateway/status?refresh=true").json()
    assert {item["id"]: item["status"] for item in status["providers"]} == {"local": "unavailable", "deepseek": "ready"}
    result = client.post("/api/gateway/test/embedding")
    assert result.status_code == 503
    assert client.get("/api/gateway/usage").json()[0]["status"] == 503
    assert client.portal.call(client.app.state.gateway.chat_text, "cloud-chat", "sample") == "OK"


def test_dashboard_configuration_is_live_and_persists(embedded, settings):
    from twin.main import create_app

    client, upstream = embedded
    html = client.get("/").text
    assert all(name in html for name in ("新增或编辑模型服务", "新增或编辑模型", "新增或编辑功能接口"))
    provider_path = "/api/gateway/providers/writing-service"
    provider = {"label": "写作服务", "base_url": "https://provider.example/v1"}
    assert client.put(provider_path, json=provider, headers={"Authorization": ""}).status_code == 403
    assert client.put(provider_path, json={**provider, "base_url": "http://testserver/v1"}).status_code == 422
    saved = client.put(provider_path, json={**provider, "api_key": "local-test-key"})
    assert saved.status_code == 200 and saved.json()["has_api_key"]
    assert "local-test-key" not in saved.text
    assert (settings.data_dir / "gateway-registry.json").stat().st_mode & 0o777 == 0o600

    model = {"id": "clips", "provider": "writing-service", "upstream_id": "real-chat", "capability": "chat"}
    assert client.put("/api/gateway/models", json=model).status_code == 200
    feature = {"label": "提取口播选题", "kind": "chat", "model_id": "clips", "system_prompt": "提取三条口播选题"}
    result = client.put("/api/features/clip-ideas", json=feature)
    assert result.status_code == 200
    path = result.json()["path"]
    assert path == "/api/features/clip-ideas/run"
    assert client.post(path, json={"text": "一段会议转写"}).json()["choices"][0]["message"]["content"] == "OK"
    assert upstream.forwarded[-1][1] == {"model": "real-chat", "messages": [
        {"role": "system", "content": "提取三条口播选题"}, {"role": "user", "content": "一段会议转写"},
    ], "stream": False}
    assert client.post("/api/gateway/test/clip-ideas", json={"text": "我的测试"}).status_code == 200
    assert upstream.forwarded[-1][1]["messages"][-1]["content"] == "我的测试"
    assert client.put("/api/features/clip-ideas", json={**feature, "enabled": False}).status_code == 200
    assert client.post(path, json={"text": "已停用"}).status_code == 409
    assert client.put("/api/features/clip-ideas", json=feature).status_code == 200

    app = create_app(settings)
    asyncio.run(app.state.model_gateway.client.aclose())
    app.state.model_gateway.client = httpx.AsyncClient(transport=httpx.MockTransport(upstream.reply))
    with TestClient(app, headers=OWNER) as restarted:
        status = restarted.get("/api/gateway/status?refresh=true")
        assert "local-test-key" not in status.text
        assert any(item["id"] == "clips" for item in status.json()["models"])
        assert restarted.post(path, json={"text": "重启后"}).status_code == 200
        moved = restarted.put(provider_path, json={**provider, "base_url": "https://second.example/v1"})
        assert not moved.json()["has_api_key"]
        assert restarted.post(path, json={"text": "换服务地址"}).status_code == 200


def test_named_embedding_interface_uses_the_selected_capability(embedded):
    client, upstream = embedded
    path = "/api/features/find-similar"
    feature = {"label": "相似内容", "kind": "embedding", "model_id": "local-embed"}
    assert client.put(path, json={**feature, "model_id": "local-chat"}).status_code == 422
    assert client.put(path, json=feature).status_code == 200
    assert client.post(path + "/run", json={"input": ["Twin"]}).json()["embeddings"] == [[0.25, 0.75]]
    assert client.post("/api/gateway/test/find-similar").json()["dimensions"] == 2


def test_ttl_is_only_forwarded_to_lm_studio_style_providers(embedded, settings, monkeypatch):
    """Ollama 不认 ttl：默认的 11434 不该收到这个字段，1234/1235 才发。"""
    from twin.main import create_app

    monkeypatch.setenv("TWIN_MODEL_TTL", "120")
    client, upstream = embedded
    body = {"model": "local-chat", "messages": [{"role": "user", "content": "hi"}]}
    assert client.post("/v1/chat/completions", json=body).status_code == 200
    assert "ttl" not in upstream.forwarded[-1][1]

    settings.local_model_base_url = "http://127.0.0.1:1235/v1"
    app = create_app(settings)
    asyncio.run(app.state.model_gateway.client.aclose())
    app.state.model_gateway.client = httpx.AsyncClient(transport=httpx.MockTransport(upstream.reply))
    with TestClient(app, headers=OWNER) as lm_studio:
        assert lm_studio.post("/v1/chat/completions", json=body).status_code == 200
    assert upstream.forwarded[-1][1]["ttl"] == 120
