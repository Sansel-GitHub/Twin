from typing import Any, Dict, List, Optional, Union

import httpx


class GatewayError(RuntimeError):
    pass


class GatewayClient:
    """只依赖 OpenAI 兼容端点：/v1/chat/completions 与 /v1/embeddings。"""

    def __init__(
        self,
        base_url: str,
        api_key: str = "",
        timeout: float = 120.0,
    ) -> None:
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = "Bearer %s" % api_key
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"), headers=headers, timeout=timeout
        )

    async def list_models(self) -> List[Dict[str, Any]]:
        response = await self._request("GET", "/v1/models")
        return response.get("data", [])

    async def chat(
        self,
        model: str,
        messages: List[Dict[str, Any]],
        temperature: Optional[float] = None,
        max_tokens: Optional[int] = None,
        **extra: Any
    ) -> Dict[str, Any]:
        body: Dict[str, Any] = {"model": model, "messages": messages}
        if temperature is not None:
            body["temperature"] = temperature
        if max_tokens is not None:
            body["max_tokens"] = max_tokens
        body.update(extra)
        return await self._request("POST", "/v1/chat/completions", json=body)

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
        except httpx.HTTPError as exc:
            raise GatewayError("gateway unreachable: %s" % exc) from exc
        if response.status_code >= 400:
            raise GatewayError(
                "gateway %s %s → %s: %s"
                % (method, path, response.status_code, response.text[:500])
            )
        return response.json()
