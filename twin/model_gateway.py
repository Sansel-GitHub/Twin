import asyncio
import logging
import os
from time import monotonic
from typing import Any, Optional

import httpx
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from twin.config import Settings
from twin.gateway import GatewayError
from twin.gateway_catalog import GatewayCatalog, Model, Provider
from twin.models import GatewayCall

logger = logging.getLogger(__name__)
ENDPOINTS = {"chat": "chat/completions", "embedding": "embeddings"}


def same_model(name: str, actual: str) -> bool:
    return name.removesuffix(":latest") == actual.removesuffix(":latest")


def model_ids(payload: dict) -> list[str]:
    return [item["id"] for item in payload["data"] if isinstance(item, dict) and isinstance(item.get("id"), str)]


class ModelGateway:
    """Adapts the Sansel Gateway's provider catalog, compatibility endpoints and call log."""

    def __init__(self, settings: Settings, session_factory):
        self.config = GatewayCatalog(settings)
        self.providers, self.models = self.config.snapshot()
        self.sessions = session_factory
        self.client = httpx.AsyncClient(timeout=httpx.Timeout(120, connect=4), trust_env=False)
        self.observations: dict[str, dict] = {}
        self.refreshed_at = -60.0
        self.refresh_lock = asyncio.Lock()
        self.revision = 0
        # 本地模型闲置多久自动卸载（秒）；0 = 不发 ttl，交给上游默认
        self.ttl_seconds = int(os.environ.get("TWIN_MODEL_TTL", "120") or 0)

    def reload_config(self) -> None:
        providers, self.models = self.config.snapshot()
        self.observations = {key: report for key, report in self.observations.items()
                             if self.providers.get(key) == providers.get(key)}
        self.providers = providers
        self.refreshed_at = -60.0
        self.revision += 1

    async def close(self) -> None:
        await self.client.aclose()

    async def refresh(self, *, force: bool = False) -> None:
        async with self.refresh_lock:
            if monotonic() - self.refreshed_at < (4 if force else 45):
                return
            revision = self.revision
            providers = self.providers
            observed = await asyncio.gather(*(self._inspect(provider) for provider in providers.values()))
            if revision == self.revision:
                self.observations = dict(zip(providers, observed, strict=True))
                self.refreshed_at = monotonic()

    async def _inspect(self, provider: Provider) -> dict:
        if not provider.enabled:
            return {"status": "disabled", "detail": "已停用", "models": []}
        if not provider.configured:
            reason = "待配置 API Key" if provider.key_required and not provider.api_key else "待配置地址"
            return {"status": "unconfigured", "detail": reason, "models": []}
        try:
            response = await self.client.get(f"{provider.base_url}/models", headers=provider.headers(), timeout=4)
            check_response(response)
            names = model_ids(response.json())
        except (GatewayError, httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            fault = exc if isinstance(exc, GatewayError) else upstream_error(exc)
            return {"status": "unavailable", "detail": str(fault), "models": []}
        return {"status": "ready", "detail": f"发现 {len(names)} 个模型", "models": names}

    def status(self) -> list[dict]:
        output = []
        for provider in self.providers.values():
            observed = self.observations.get(provider.id)
            if observed is None:
                status = "unchecked" if provider.configured else "unconfigured"
                if not provider.enabled:
                    status = "disabled"
                observed = {"status": status, "detail": "", "models": []}
            output.append({"id": provider.id, "label": provider.label, "base_url": provider.base_url,
                           "enabled": provider.enabled, "has_api_key": bool(provider.api_key), **observed})
        return output

    def _catalog(self) -> dict[str, Model]:
        catalog = dict(self.models)
        for provider, report in self.observations.items():
            configured = [model for model in self.models.values() if model.provider == provider]
            for name in report.get("models", []):
                registered = next((model for model in configured if same_model(name, model.upstream_id)), None)
                identifier = f"{provider}/{name}"
                capability = registered.capability if registered else (
                    "embedding" if "embed" in name.lower() or name.lower().startswith("bge-") else "chat"
                )
                catalog.setdefault(identifier, Model(identifier, provider, name, capability))
        return catalog

    def list_models(self) -> list[dict]:
        available = []
        for model in self._catalog().values():
            state = self.observations.get(model.provider, {})
            match = any(same_model(name, model.upstream_id) for name in state.get("models", []))
            available.append({"id": model.id, "object": "model", "owned_by": model.provider,
                              "upstream_model": model.upstream_id, "capabilities": [model.capability],
                              "registered": model.id in self.models,
                              "available": match if state else None})
        return available

    async def model_capability(self, model_id: str) -> str | None:
        model = self._catalog().get(model_id)
        if model is None and model_id.partition("/")[0] in self.providers:
            await self.refresh()
            model = self._catalog().get(model_id)
        return model.capability if model else None

    async def _resolve(self, operation: str, data: dict) -> tuple[Model, Provider]:
        model_id = data.get("model")
        if not isinstance(model_id, str):
            raise GatewayError("模型未在 Twin 网关配置", 404)
        model = self._catalog().get(model_id)
        if model is None and "/" in model_id and model_id.partition("/")[0] in self.providers:
            await self.refresh()
            model = self._catalog().get(model_id)
        if model is None:
            raise GatewayError("模型未在 Twin 网关配置", 404)
        if model.capability != operation:
            raise GatewayError("模型能力与请求类型不匹配", 400)
        provider = self.providers[model.provider]
        if not provider.enabled:
            raise GatewayError(f"{provider.label}已停用", 503)
        if not provider.configured:
            raise GatewayError(f"{provider.label}尚未配置", 503)
        return model, provider

    async def request(self, operation: str, data: dict, *, probe: bool = False,
                      timeout: Optional[float] = None) -> dict:
        model, provider = await self._resolve(operation, data)
        start = monotonic()
        request_body = {**data, "model": model.upstream_id}
        if operation == "chat" and model.provider == "local" and self.ttl_seconds > 0:
            request_body.setdefault("ttl", self.ttl_seconds)
        if probe and operation == "chat" and provider.base_url == "https://api.deepseek.com/v1":
            request_body["thinking"] = {"type": "disabled"}
        try:
            options: dict[str, Any] = {"timeout": httpx.Timeout(timeout, connect=4)} if timeout else {}
            response = await self.client.post(f"{provider.base_url}/{ENDPOINTS[operation]}",
                                              headers=provider.headers(), json=request_body, **options)
            check_response(response)
            payload = response.json()
            if not isinstance(payload, dict):
                raise GatewayError("上游返回了无效的响应", 502)
        except (httpx.HTTPError, ValueError, GatewayError) as exc:
            fault = exc if isinstance(exc, GatewayError) else upstream_error(exc)
            self.record(model, operation, fault.status, start)
            if fault is exc:
                raise
            raise fault from exc
        self.record(model, operation, response.status_code, start, payload.get("usage"))
        return payload

    async def open_stream(self, data: dict):
        model, provider = await self._resolve("chat", data)
        start = monotonic()
        stream_body = {**data, "model": model.upstream_id}
        if model.provider == "local" and self.ttl_seconds > 0:
            stream_body.setdefault("ttl", self.ttl_seconds)
        request = self.client.build_request("POST", f"{provider.base_url}/{ENDPOINTS['chat']}",
                                            headers=provider.headers(), json=stream_body)
        response = None
        try:
            response = await self.client.send(request, stream=True)
            check_response(response)
            if "text/event-stream" not in response.headers.get("content-type", ""):
                raise GatewayError("上游没有返回流式响应", 502)
        except (httpx.HTTPError, GatewayError) as exc:
            if response is not None:
                await response.aclose()
            fault = exc if isinstance(exc, GatewayError) else upstream_error(exc)
            self.record(model, "chat.stream", fault.status, start)
            if fault is exc:
                raise
            raise fault from exc

        async def chunks():
            status = 499
            try:
                async for chunk in response.aiter_bytes():
                    yield chunk
                status = response.status_code
            except httpx.HTTPError:
                status = 502
                raise
            finally:
                await response.aclose()
                self.record(model, "chat.stream", status, start)

        return chunks()

    def record(self, model: Model, operation: str, status: int, start: float, usage: Optional[dict] = None) -> None:
        usage = usage if isinstance(usage, dict) else {}
        fields = ("prompt_tokens", "completion_tokens", "total_tokens")
        tokens = {name: value for name in fields if type(value := usage.get(name)) is int and value >= 0}
        try:
            with self.sessions() as session:
                session.add(GatewayCall(provider=model.provider, model=model.id, operation=operation,
                                        status=status, duration_ms=round((monotonic() - start) * 1000), **tokens))
                session.commit()
        except SQLAlchemyError:
            logger.warning("Could not write model gateway usage metadata")

    def usage(self) -> list[dict]:
        with self.sessions() as session:
            calls = session.scalars(select(GatewayCall).order_by(GatewayCall.id.desc()).limit(50)).all()
            return [{"provider": call.provider, "model": call.model, "operation": call.operation,
                     "status": call.status, "duration_ms": call.duration_ms, "total_tokens": call.total_tokens,
                     "created_at": call.created_at.isoformat() + "Z"} for call in calls]


def check_response(response: httpx.Response) -> None:
    if response.is_success:
        return
    status = response.status_code
    if status in {401, 403}:
        raise GatewayError(f"上游鉴权失败（HTTP {status}）", 502)
    if status == 429:
        raise GatewayError("上游暂时限流（HTTP 429）", 429)
    raise GatewayError(f"上游返回 HTTP {status}", status if 400 <= status < 500 else 502)


def upstream_error(exc: Exception) -> GatewayError:
    if isinstance(exc, httpx.TimeoutException):
        return GatewayError("上游连接或请求超时", 504)
    if isinstance(exc, httpx.HTTPError):
        return GatewayError("无法连接上游模型服务", 503)
    return GatewayError("上游返回了无效的数据", 502)
