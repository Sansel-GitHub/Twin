from pathlib import Path
from time import monotonic
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from pydantic import BaseModel, ConfigDict, Field, SecretStr, StringConstraints

from twin.api.features import SLUG, feature_messages
from twin.api.tools import LOCAL_HOSTS, require_owner
from twin.features import read_feature
from twin.gateway import GatewayError
from twin.gateway_catalog import Model

router = APIRouter(tags=["model gateway"], dependencies=[Depends(require_owner)])


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    model: str = Field(min_length=1, max_length=200)
    messages: list[dict] = Field(min_length=1)
    stream: bool = False


class EmbeddingRequest(BaseModel):
    model_config = ConfigDict(extra="allow")
    model: str = Field(min_length=1, max_length=200)
    input: str | list[str]


Name = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class ProviderUpdate(BaseModel):
    label: Name
    base_url: Annotated[str, StringConstraints(strip_whitespace=True, max_length=1000)]
    api_key: SecretStr | None = None
    enabled: bool = True


class ModelUpdate(BaseModel):
    id: Name
    provider: Name
    upstream_id: Name
    capability: Literal["chat", "embedding"]


class ProbeInput(BaseModel):
    text: str = Field(min_length=1, max_length=4000)


def embedded(request: Request):
    service = request.app.state.model_gateway
    if service is None:
        raise HTTPException(status_code=409, detail="当前使用外置网关，请访问配置的上游地址。")
    return service


def public_error(exc: GatewayError) -> JSONResponse:
    return JSONResponse(status_code=exc.status, content={"error": {"message": str(exc), "type": "gateway_error"}})


@router.get("/", include_in_schema=False)
@router.get("/gateway", include_in_schema=False)
def dashboard():
    return FileResponse(Path(__file__).resolve().parents[1] / "static" / "gateway.html", media_type="text/html")


@router.get("/v1/models")
async def list_models(request: Request):
    service = embedded(request)
    await service.refresh()
    return {"object": "list", "data": service.list_models()}


@router.post("/v1/chat/completions")
async def chat(request: Request, body: ChatRequest):
    service = embedded(request)
    payload = body.model_dump(exclude_none=True)
    try:
        if body.stream:
            return StreamingResponse(await service.open_stream(payload), media_type="text/event-stream",
                                     headers={"Cache-Control": "no-cache"})
        return await service.request("chat", payload)
    except GatewayError as exc:
        return public_error(exc)


@router.post("/v1/embeddings")
async def embeddings(request: Request, body: EmbeddingRequest):
    service = embedded(request)
    try:
        return await service.request("embedding", body.model_dump(exclude_none=True))
    except GatewayError as exc:
        return public_error(exc)


@router.get("/api/gateway/status")
async def status(request: Request, refresh: bool = False):
    service = request.app.state.model_gateway
    if service is not None:
        if refresh:
            await service.refresh(force=True)
        return {"mode": "embedded", "endpoint": "/v1", "providers": service.status(), "models": service.list_models()}
    endpoint = request.app.state.settings.gateway_base_url
    try:
        models = await request.app.state.gateway.list_models(timeout=5)
    except GatewayError as exc:
        provider = {"id": "external", "label": "外置网关", "status": "unavailable", "detail": str(exc), "models": []}
        models = []
    else:
        provider = {"id": "external", "label": "外置网关", "status": "ready", "detail": f"发现 {len(models)} 个模型",
                    "models": [entry["id"] for entry in models if isinstance(entry, dict) and "id" in entry]}
    return {"mode": "external", "endpoint": endpoint, "providers": [provider], "models": models}


@router.put("/api/gateway/providers/{identifier}")
async def put_provider(identifier: str, request: Request, body: ProviderUpdate):
    service = embedded(request)
    if not SLUG.fullmatch(identifier):
        raise HTTPException(422, detail="服务 ID 以小写英文字母开头，可用数字、下划线和短横线。")
    address = body.base_url.rstrip("/")
    try:
        parsed = urlsplit(address)
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        incoming_port = request.url.port or (443 if request.url.scheme == "https" else 80)
        local_addresses = LOCAL_HOSTS | {"0.0.0.0", "::"}
        if port == incoming_port and (parsed.hostname == request.url.hostname or
                                      parsed.hostname in local_addresses and request.url.hostname in local_addresses):
            raise HTTPException(422, detail="请填模型供应商的地址。Twin 的地址会让请求进入循环。")
        api_key = body.api_key.get_secret_value().strip() if body.api_key is not None else None
        service.config.put_provider(identifier, body.label, address, body.enabled, api_key)
    except ValueError as exc:
        raise HTTPException(422, detail="请填写有效的 HTTP(S) 服务地址，地址内无需密钥或查询参数。") from exc
    service.reload_config()
    return next(provider for provider in service.status() if provider["id"] == identifier)


@router.put("/api/gateway/models")
async def put_model(request: Request, body: ModelUpdate):
    service = embedded(request)
    if body.provider not in service.providers:
        raise HTTPException(422, detail="请先保存模型服务。")
    previous = service.models.get(body.id)
    if previous and previous.capability != body.capability:
        raise HTTPException(409, detail="这个模型 ID 已有固定能力，请为另一种能力登记新模型 ID。")
    service.config.put_model(Model(body.id, body.provider, body.upstream_id, body.capability))
    service.reload_config()
    return next(model for model in service.list_models() if model["id"] == body.id)


@router.get("/api/gateway/usage")
async def usage(request: Request):
    service = request.app.state.model_gateway
    return service.usage() if service is not None else []


@router.post("/api/gateway/test/{task_type}")
async def test_route(task_type: str, request: Request, body: ProbeInput | None = None):
    with request.app.state.tools.session_factory() as session:
        feature = read_feature(session, task_type)
        if feature is None:
            raise HTTPException(status_code=404, detail="没有这条模型路由。")
        if not feature["enabled"] or feature["kind"] == "tool":
            raise HTTPException(status_code=409, detail="请选择已启用的聊天或向量功能进行样例测试。")
        model = feature["model_id"]
    gateway = request.app.state.gateway
    service = request.app.state.model_gateway
    start = monotonic()
    try:
        if feature["kind"] == "embedding":
            sample = body.text if body else "Twin 向量接口联调"
            if service is not None:
                data = await service.request("embedding", {"model": model, "input": sample})
                dimensions = len(data["data"][0]["embedding"])
            else:
                dimensions = len((await gateway.embed(model, sample))[0])
            result: dict[str, Any] = {"dimensions": dimensions}
        else:
            messages = feature_messages(feature, body.text if body else "只回复 OK。")
            limit = 256 if body else 16
            payload = {"model": model, "messages": messages, "max_tokens": limit}
            data = (await service.request("chat", payload, probe=not body) if service is not None
                    else await gateway.chat(model, messages, max_tokens=limit))
            result = {"text": data["choices"][0]["message"].get("content") or ""}
    except GatewayError as exc:
        raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
    except (IndexError, KeyError, TypeError) as exc:
        raise HTTPException(status_code=502, detail="模型返回内容格式异常。") from exc
    return {"model": model, "duration_ms": round((monotonic() - start) * 1000), **result}
