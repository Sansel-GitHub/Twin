import asyncio
import json
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Callable, Optional

import httpx

API = "https://open.feishu.cn/open-apis"
TOKEN_URL = "https://accounts.feishu.cn/oauth/v3/token"
# 飞书会话本身允许发大文件（帮助中心说明最高 100 GB），这里是 Twin 自己的保护上限。
# iPhone 语音备忘录约 1 MB/分钟，2 小时约 120 MB；留到 500 MiB 足够，
# 但下载产物仍受工具产物存储 512 MiB 的单文件上限约束。
MAX_RECORDING_BYTES = 500 * 1024 * 1024
MAX_REPLY_FILE_BYTES = 30_000_000


class FeishuError(Exception):
    pass


def response_data(response: httpx.Response, operation: str) -> dict:
    try:
        body = response.json()
    except ValueError as exc:
        raise FeishuError(f"{operation} returned an unreadable response (HTTP {response.status_code})") from exc
    if not isinstance(body, dict) or not response.is_success or body.get("code") != 0:
        code = body.get("code") if isinstance(body, dict) else None
        message = str(body.get("msg") or "").strip() if isinstance(body, dict) else ""
        if code == 234037:
            raise FeishuError("附件超过 Twin 的 500 MiB 下载上限，请调大 MAX_RECORDING_BYTES 或压缩后重发。")
        if code == 99991672:
            # 飞书的 msg 里带着缺少的权限清单和开通链接，不能只报一个数字。
            raise FeishuError(f"{operation} failed：应用缺少权限。飞书提示：{message[:400]}")
        suffix = f", Feishu code {code}" if isinstance(code, int) else ""
        detail = f"：{message[:300]}" if message else ""
        raise FeishuError(f"{operation} failed (HTTP {response.status_code}{suffix}){detail}")
    return body


class FeishuClient:
    def __init__(self, app_id: str, secret: str, http: Optional[httpx.AsyncClient] = None,
                 credentials: Optional[Callable[[], object]] = None):
        self.app_id = app_id
        self.secret = secret
        # 扫码接入会在运行中替换凭据：每次取 token 前问一次存储，变了就丢弃旧 token。
        self._credentials = credentials
        self.http = http or httpx.AsyncClient(timeout=httpx.Timeout(90, connect=8))
        self.token = ""
        self.token_expires = 0.0
        self.token_lock = asyncio.Lock()

    def _refresh_credentials(self) -> None:
        if self._credentials is None:
            return
        current = self._credentials()
        if current is None:
            return
        app_id = str(getattr(current, "app_id", "") or "")
        secret = str(getattr(current, "app_secret", "") or "")
        if (app_id, secret) != (self.app_id, self.secret):
            self.app_id = app_id
            self.secret = secret
            self.token = ""
            self.token_expires = 0.0

    @property
    def configured(self) -> bool:
        self._refresh_credentials()
        return bool(self.app_id and self.secret)

    async def close(self) -> None:
        await self.http.aclose()

    async def headers(self) -> dict:
        self._refresh_credentials()
        if not self.configured:
            raise FeishuError("飞书应用凭据尚未配置。")
        async with self.token_lock:
            if time.monotonic() >= self.token_expires:
                response = await self.http.post(TOKEN_URL, auth=(self.app_id, self.secret), data={
                    "grant_type": "client_credentials",
                })
                body = response_data(response, "Feishu token")
                token = body.get("access_token")
                expiry = body.get("expires_in")
                if not isinstance(token, str) or not token or not isinstance(expiry, int) or expiry <= 0:
                    raise FeishuError("Feishu returned an invalid tenant token")
                self.token = token
                self.token_expires = time.monotonic() + max(0, expiry - 60)
            return {"Authorization": f"Bearer {self.token}"}

    @asynccontextmanager
    async def download(self, message_id: str, file_key: str, kind: str = "file"):
        # kind: file | image —— 飞书用同一个资源接口，靠 type 区分
        async with self.http.stream("GET", f"{API}/im/v1/messages/{message_id}/resources/{file_key}",
                                    headers=await self.headers(), params={"type": kind}) as response:
            if not response.is_success or "application/json" in response.headers.get("content-type", "").lower():
                await response.aread()
                response_data(response, "Feishu attachment download")
                raise FeishuError("Feishu attachment response contains no binary file")
            length = response.headers.get("content-length", "")
            if length.isdecimal() and int(length) > MAX_RECORDING_BYTES:
                raise FeishuError("附件超过 Twin 的 500 MiB 下载上限，请调大 MAX_RECORDING_BYTES 或压缩后重发。")
            yield response.aiter_bytes(chunk_size=64 * 1024)

    async def upload_transcript(self, path: Path) -> str:
        if path.stat().st_size > MAX_REPLY_FILE_BYTES:
            raise FeishuError("逐字稿超过飞书回复附件的大小上限，可从 Twin 下载。")
        headers = await self.headers()
        with path.open("rb") as handle:
            response = await self.http.post(f"{API}/im/v1/files", headers=headers,
                                            data={"file_type": "stream", "file_name": path.name},
                                            files={"file": (path.name, handle, "application/octet-stream")})
        data = response_data(response, "Feishu file upload").get("data")
        key = data.get("file_key") if isinstance(data, dict) else None
        if not isinstance(key, str) or not key:
            raise FeishuError("Feishu returned no uploaded file key")
        return key

    async def send_text(self, open_id: str, text: str) -> None:
        """主动私聊：自动发布这类没有"被回复消息"的场景用。"""
        response = await self.http.post(
            f"{API}/im/v1/messages", headers=await self.headers(),
            params={"receive_id_type": "open_id"},
            json={"receive_id": open_id, "msg_type": "text",
                  "content": json.dumps({"text": text}, ensure_ascii=False)},
        )
        response_data(response, "Feishu message send")

    async def reply(self, message_id: str, uuid: str, kind: str, content: dict) -> None:
        response = await self.http.post(f"{API}/im/v1/messages/{message_id}/reply", headers=await self.headers(), json={
            "uuid": uuid, "msg_type": kind, "content": json.dumps(content, ensure_ascii=False),
        })
        response_data(response, "Feishu message reply")
