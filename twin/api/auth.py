"""本机所有者鉴权：管理接口只接受本机请求或 Bearer token。"""

import secrets

from fastapi import HTTPException, Request

LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


def require_owner(request: Request) -> None:
    token = request.app.state.settings.tools_token
    scheme, _, value = request.headers.get("authorization", "").partition(" ")
    if token and scheme.lower() == "bearer" and secrets.compare_digest(value.encode(), token.encode()):
        return
    origin = request.headers.get("origin")
    if (request.client and request.client.host in LOCAL_HOSTS and request.url.hostname in LOCAL_HOSTS
            and (origin is None or origin == f"{request.url.scheme}://{request.url.netloc}")):
        return
    raise HTTPException(status_code=403, detail="管理接口只接受本机请求或配置好的 Bearer token")
