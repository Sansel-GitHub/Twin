from typing import Any, Dict, List, Optional, Union

import httpx


class GatewayError(RuntimeError):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


class GatewayClient:
    """只依赖 OpenAI 兼容端点：/v1/chat/completions 与 /v1/embeddings。"""

    def __init__(
        self,
        base_url: str,
        api_key: str = "",
        timeout: float = 120.0,
        transport: Optional[httpx.AsyncBaseTransport] = None,
    ) -> None:
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = "Bearer %s" % api_key
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), headers=headers, timeout=timeout,
            transport=transport,
        )

    async def list_models(self, timeout: Optional[float] = None) -> List[Dict[str, Any]]:
        options = {"timeout": timeout} if timeout is not None else {}
        response = await self._request("GET", "/v1/models", **options)
        return response.get("data", [])

    async def chat(
        self,
        model: str,
        messages: List[Dict[str, Any]],
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        timeout: Optional[float] = None,
        **extra: Any
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {"model": model, "messages": messages}
        if temperature is not None:
            body["temperature"] = temperature
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        body.update(extra)
        options = {"timeout": timeout} if timeout is not None else {}
        return await self._request("POST", "/v1/chat/completions", json=body, **options)

    async def chat_text(self, model: str, prompt: str, **kwargs: Any) -> str:
        data = await self.chat(
            model,
            [{"role": "user", "content": prompt}],
            **kwargs
        )
        try:
            return data["choices"][0]["message"]["content"]
        except (KeyError, IndexError) as exc:
            raise GatewayError("unexpected chat response: %r" % data) from exc

    async def embed(
        self, model: str, texts: Union[str, List[str]]
    ) -> List[List[float]]:
        if isinstance(texts, str):
            texts = [texts]
        data = await self._request(
            "POST", "/v1/embeddings", json={"model": model, "input": texts}
        )
        try:
            return [entry["embedding"] for entry in data["data"]]
        except (KeyError, TypeError) as exc:
            raise GatewayError("unexpected embedding response: %r" % data) from exc

    async def close(self) -> None:
        await self._client.aclose()

    async def _request(self, method: str, path: str, **kwargs: Any) -> Dict[str, Any]:
        try:
            response = await self._client.request(method, path, **kwargs)
        except httpx.TimeoutException as exc:
            raise GatewayError("网关请求超时", 504) from exc
        except httpx.HTTPError as exc:
            raise GatewayError("无法连接模型网关", 503) from exc
        if response.status_code >= 400:
            raise GatewayError(f"网关返回 HTTP {response.status_code}", response.status_code)
        try:
            result = response.json()
        except ValueError as exc:
            raise GatewayError("网关返回了无法解析的数据") from exc
        if not isinstance(result, dict):
            raise GatewayError("网关响应格式异常")
        return result
