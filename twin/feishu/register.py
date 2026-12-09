"""飞书「扫码一键创建应用」：拿到凭据、自检、落库、重启长连接。

这是飞书官方提供的 Device Authorization Grant 流程：用户扫码确认后，
应用和权限/事件由平台创建，Twin 只负责接收凭据并验证。
"""

import asyncio
import io
import logging
from typing import Callable, Optional
from uuid import uuid4

import lark_oapi as lark
import qrcode
import qrcode.image.svg
from lark_oapi.scene.registration.errors import AppAccessDeniedError, AppExpiredError, RegisterAppError

from twin.connectors.credentials import ConnectorCredentials, CredentialError, CredentialStore
from twin.feishu.client import API, FeishuClient, FeishuError, response_data

logger = logging.getLogger(__name__)

# 飞书官方「智能体应用」的完整权限清单，加上 Twin 发布云文档需要的三项。
# 一次申请完，后续加功能不必再让用户补权限；确认页由用户自己核对。
ADDONS = {
    "preset": False,
    "scopes": {
        "tenant": [
            "application:application:self_manage",
            "application:bot.menu:write",
            "application:bot.basic_info:read",
            "application:app_slash_command:read",
            "application:app_slash_command:write",
            "cardkit:card:read",
            "cardkit:card:write",
            "contact:contact.base:readonly",
            "docs:document.comment:create",
            "docs:document.comment:delete",
            "docs:document.comment:read",
            "docs:document.comment:update",
            "docs:document.comment:write_only",
            "docx:document:readonly",
            "docx:document:write_only",
            "docx:document.block:convert",
            "docx:document:create",
            "docx:document",
            "drive:drive",
            "drive:drive.metadata:readonly",
            "im:chat.members:bot_access",
            "im:chat:read",
            "im:chat:update",
            "im:chat:create",
            "im:message.group_at_msg.include_bot:readonly",
            "im:message.group_at_msg:readonly",
            "im:message.p2p_msg:readonly",
            "im:message.pins:read",
            "im:message.pins:write_only",
            "im:message.reactions:read",
            "im:message.reactions:write_only",
            "im:message:readonly",
            "im:message:send_as_bot",
            "im:message:send_multi_users",
            "im:message:send_sys_msg",
            "im:message:update",
            "im:resource",
            "wiki:node:read",
        ],
        "user": ["offline_access"],
    },
    "events": {
        "items": {
            "tenant": [
                "im.message.receive_v1",
                "im.message.reaction.created_v1",
                "im.message.reaction.deleted_v1",
                "im.chat.member.bot.added_v1",
                "im.chat.member.bot.deleted_v1",
                "drive.notice.comment_add_v1",
            ],
        },
    },
    "callbacks": {"items": ["card.action.trigger"]},
}

APP_PRESET = {
    "name": "Twin 数字分身",
    "desc": "把录音、链接和收藏变成可写作的个人知识库。",
}


def qr_svg(url: str) -> str:
    image = qrcode.make(url, image_factory=qrcode.image.svg.SvgPathImage, box_size=6)
    buffer = io.BytesIO()
    image.save(buffer)
    return buffer.getvalue().decode("utf-8")


async def verify_credentials(app_id: str, app_secret: str, owner_open_id: str) -> tuple[str, list[str]]:
    """取一次 tenant token 并读取机器人信息；测试消息失败只记为警告。"""
    warnings: list[str] = []
    client = FeishuClient(app_id, app_secret)
    try:
        await client.headers()
        response = await client.http.get(f"{API}/bot/v3/info", headers=await client.headers())
        data = response_data(response, "Feishu bot info")
        bot = data.get("bot") or {}
        name = str(bot.get("app_name") or "")
        if owner_open_id:
            try:
                await client.send_text(owner_open_id, "Twin 已连接飞书，可以在这里发录音、链接或图片了。")
            except FeishuError as exc:
                warnings.append(f"应用已创建，但测试消息发送失败：{exc}")
        return name, warnings
    finally:
        await client.close()


class FeishuRegistration:
    def __init__(self, store: CredentialStore, on_saved: Optional[Callable[[ConnectorCredentials], None]] = None):
        self.store = store
        self.on_saved = on_saved
        self.sessions: dict[str, dict] = {}

    def start(self, app_id: str = "") -> dict:
        session_id = uuid4().hex
        state: dict[str, object] = {
            "session_id": session_id,
            "mode": "repair" if app_id else "create",
            "app_id": app_id,
            "status": "waiting",
            "url": "",
            "qr_svg": "",
            "expires_in": 0,
            "bot_name": "",
            "owner_open_id": "",
            "message": "正在向飞书申请二维码…",
            "warnings": [],
            "restart": {},
        }
        self.sessions[session_id] = state
        asyncio.create_task(self._run(session_id, app_id), name=f"feishu-register-{session_id}")
        return dict(state)

    def status(self, session_id: str) -> Optional[dict]:
        state = self.sessions.get(session_id)
        return dict(state) if state is not None else None

    async def _run(self, session_id: str, app_id: str = "") -> None:
        state = self.sessions[session_id]

        def on_qr(info: dict) -> None:
            state["url"] = str(info.get("url") or "")
            state["expires_in"] = int(info.get("expire_in") or 0)
            state["message"] = "请用飞书扫码并在确认页点「确认」"
            if state["url"]:
                state["qr_svg"] = qr_svg(state["url"])

        try:
            options = {"on_qr_code": on_qr, "addons": ADDONS, "source": "twin"}
            if app_id:
                options["app_id"] = app_id
            else:
                options["app_preset"] = APP_PRESET
                options["create_only"] = True
            result = await lark.aregister_app(**options)
            returned_app_id = str(result.get("client_id") or "")
            app_id = returned_app_id or app_id
            app_secret = str(result.get("client_secret") or "")
            user_info = result.get("user_info") or {}
            owner_open_id = str(user_info.get("open_id") or "")
            if app_id and not app_secret:
                # 更新已有应用时只返回配置结果，Secret 仍用上次扫码保存的那份。
                stored = self.store.load()
                if stored is None or stored.app_id != app_id:
                    raise CredentialError("更新应用时没有拿到 Secret，请重新扫码创建")
                app_secret = stored.app_secret
            if not app_id or not app_secret:
                raise CredentialError("飞书没有返回 App ID / App Secret")
            state["status"] = "verifying"
            state["message"] = "应用已创建，正在验证凭据…"
            bot_name, warnings = await verify_credentials(app_id, app_secret, owner_open_id)
            self.store.save(app_id, app_secret, owner_open_id)
            saved = ConnectorCredentials(app_id, app_secret, owner_open_id)
            if self.on_saved is not None:
                self.on_saved(saved)
            state.update(
                status="created",
                app_id=app_id,
                bot_name=bot_name,
                owner_open_id=owner_open_id,
                warnings=warnings,
                message="已补齐权限，飞书已连接" if app_id else "飞书已连接",
                restart={"auto_reload": True, "hint": "飞书连接器会在约 2 秒内自动重载新凭据"},
            )
        except AppAccessDeniedError:
            state.update(status="error", message="你在飞书里取消了授权，可以重新生成二维码。")
        except AppExpiredError:
            state.update(status="error", message="二维码已过期，请重新生成。")
        except RegisterAppError as exc:
            logger.warning("feishu registration failed: %s", exc)
            state.update(status="error", message=f"飞书注册失败：{exc.description or exc.code}")
        except (CredentialError, FeishuError, OSError, ValueError) as exc:
            logger.warning("feishu registration validation failed: %s", exc)
            state.update(status="error", message=f"应用已创建，但验证失败：{exc}")
        except Exception as exc:
            logger.exception("feishu registration crashed")
            state.update(status="error", message=f"扫码接入失败：{str(exc)[:200]}")
