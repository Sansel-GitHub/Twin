"""Twin 作为 MCP Client：连接外部 MCP Server，发现工具并调用。"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, AsyncIterator, List, Optional

try:
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client
    from mcp.client.streamable_http import streamable_http_client
    MCP_AVAILABLE = True
except ModuleNotFoundError:  # 管理页仍可打开，连接时再给出安装提示
    # 可选依赖：未安装时保留 None，连接时再由 MCP_AVAILABLE 给出安装提示。
    ClientSession = None  # type: ignore[assignment,misc]
    StdioServerParameters = None  # type: ignore[assignment,misc]
    stdio_client = None  # type: ignore[assignment]
    streamable_http_client = None  # type: ignore[assignment]
    MCP_AVAILABLE = False
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from twin.models import MCPServer

NAME = re.compile(r"[a-z][a-z0-9_-]{0,39}")
BASE_ENV_KEYS = {
    "PATH", "HOME", "LANG", "TMPDIR", "USER", "SHELL",
    "PYTHONIOENCODING", "PYTHONUNBUFFERED",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "no_proxy", "ALL_PROXY", "SSL_CERT_FILE",
}

logger = logging.getLogger("twin.mcp_client")


class McpClientError(Exception):
    pass


def _venv_server(name: str, label: str, python: str, cwd: str, args: List[str]) -> Optional[dict]:
    if not python or not cwd or not os.path.isfile(python) or not os.path.isdir(cwd):
        return None
    return {"name": name, "label": label, "transport": "stdio",
            "command": python, "args": args, "cwd": cwd}


def default_servers() -> List[dict]:
    """安装脚本写好 TWIN_*_PYTHON / TWIN_*_CWD 后，首次启动自动登记这些外部服务。"""
    candidates = [
        _venv_server("infomcp", "infomcp 转写/OCR",
                     os.environ.get("TWIN_INFOMCP_PYTHON", ""),
                     os.environ.get("TWIN_INFOMCP_CWD", ""),
                     ["-m", "infomcp.mcp_server"]),
        _venv_server("douyin", "douyin 抖音转写",
                     os.environ.get("TWIN_DOUYIN_PYTHON", ""),
                     os.environ.get("TWIN_DOUYIN_CWD", ""),
                     ["-m", "douyin_mcp.server"]),
        _venv_server("xinfo", "xinfo X 长文",
                     os.environ.get("TWIN_XINFO_PYTHON", ""),
                     os.environ.get("TWIN_XINFO_CWD", ""),
                     ["-m", "xinfo.server"]),
    ]
    return [server for server in candidates if server is not None]


class McpServerService:
    def __init__(self, session_factory, marker: Optional[Path] = None):
        self.sessions = session_factory
        # 预置只做一次：用户删掉默认服务后，下次启动不能再把它加回来。
        self.marker = marker

    def list(self) -> List[dict]:
        with self.sessions() as session:
            rows = session.scalars(select(MCPServer).order_by(MCPServer.created_at)).all()
            return [self.serialize(row) for row in rows]

    def ensure_defaults(self) -> List[str]:
        """只在第一次启动时按安装脚本的环境变量预置外部服务，之后一个字都不改。"""
        servers = default_servers()
        if not servers or self.marker is None or self.marker.is_file():
            return []
        with self.sessions() as session:
            if session.scalar(select(MCPServer).limit(1)) is not None:
                self._mark_seeded()
                return []
            try:
                for values in servers:
                    session.add(MCPServer(**self._normalize(values)))
                session.commit()
            except IntegrityError:
                session.rollback()
                logger.warning("default MCP servers were created by another process; keeping existing rows")
                self._mark_seeded()
                return []
        self._mark_seeded()
        return [values["name"] for values in servers]

    def refresh_defaults(self) -> List[str]:
        """默认服务的命令或目录被删了（比如 MCP 目录搬进仓库），按当前环境重新指过去。

        只修「路径已经不存在」的默认服务；用户自己配过且在的，一个字都不动。
        """
        servers = default_servers()
        if not servers:
            return []
        repaired: List[str] = []
        with self.sessions() as session:
            for values in servers:
                row = session.scalar(select(MCPServer).where(MCPServer.name == values["name"]))
                if row is None or row.transport != "stdio":
                    continue
                if os.path.isfile(row.command) and (not row.cwd or os.path.isdir(row.cwd)):
                    continue
                normalized = self._normalize(values)
                row.command = normalized["command"]
                row.args_json = normalized["args_json"]
                row.cwd = normalized["cwd"]
                row.status = "unchecked"
                row.last_error = None
                repaired.append(row.name)
            if repaired:
                session.commit()
        if repaired:
            logger.warning("default MCP servers repointed at their new paths: %s", ", ".join(repaired))
        return repaired

    def _mark_seeded(self) -> None:
        if self.marker is None:
            return
        self.marker.parent.mkdir(parents=True, exist_ok=True)
        self.marker.write_text("default external MCP servers were seeded on first start\n", encoding="utf-8")

    def get(self, server_id: str) -> dict:
        with self.sessions() as session:
            return self.serialize(self._row(session, server_id))

    def get_by_name(self, name: str) -> dict:
        with self.sessions() as session:
            row = session.scalar(select(MCPServer).where(MCPServer.name == name))
            if row is None:
                raise McpClientError(f"找不到名为 {name} 的外部 MCP 服务，请先在 /mcp 页接入。")
            return self.serialize(row)

    def create(self, values: dict) -> dict:
        normalized = self._normalize(values)
        with self.sessions() as session:
            if session.scalar(select(MCPServer).where(MCPServer.name == normalized["name"])) is not None:
                raise McpClientError("这个服务名称已经存在")
            row = MCPServer(**normalized)
            session.add(row)
            session.commit()
            return self.serialize(row)

    def update(self, server_id: str, values: dict) -> dict:
        normalized = self._normalize(values)
        with self.sessions() as session:
            row = self._row(session, server_id)
            duplicate = session.scalar(select(MCPServer).where(MCPServer.name == normalized["name"]))
            if duplicate is not None and duplicate.id != row.id:
                raise McpClientError("这个服务名称已经存在")
            changed = any(getattr(row, key) != value for key, value in normalized.items())
            for key, value in normalized.items():
                setattr(row, key, value)
            if not row.enabled:
                row.status = "disabled"
            elif changed:
                row.status = "unchecked"
                row.last_error = None
                row.tools_json = "[]"
            session.commit()
            return self.serialize(row)

    def delete(self, server_id: str) -> dict:
        with self.sessions() as session:
            row = self._row(session, server_id)
            session.delete(row)
            session.commit()
            return {"deleted": True, "id": server_id}

    def _row(self, session, server_id: str) -> MCPServer:
        row = session.get(MCPServer, server_id)
        if row is None:
            raise KeyError("mcp server not found")
        return row

    def _normalize(self, values: dict) -> dict:
        name = str(values.get("name", "")).strip()
        if not NAME.fullmatch(name):
            raise McpClientError("服务名称以小写英文字母开头，可含数字、下划线和短横线，最长 40 字符。")
        transport = str(values.get("transport", "stdio")).strip()
        if transport not in {"stdio", "http"}:
            raise McpClientError("传输方式只能是 stdio 或 http。")
        args = values.get("args", [])
        if not isinstance(args, list) or any(not isinstance(item, str) for item in args):
            raise McpClientError("启动参数必须是字符串数组。")
        env = values.get("env", {})
        if not isinstance(env, dict) or any(not isinstance(k, str) or not isinstance(v, str) for k, v in env.items()):
            raise McpClientError("环境变量必须是字符串键值对象。")
        command = str(values.get("command", "")).strip()
        url = str(values.get("url", "")).strip()
        if transport == "stdio" and not command:
            raise McpClientError("stdio 服务需要填写启动命令。")
        if transport == "http" and not url.startswith(("http://", "https://")):
            raise McpClientError("HTTP 服务需要填写 http(s) 地址。")
        return {
            "name": name,
            "label": str(values.get("label", "")).strip()[:160] or name,
            "transport": transport,
            "command": command[:500],
            "args_json": json.dumps(args, ensure_ascii=False),
            "cwd": str(values.get("cwd", "")).strip()[:500],
            "env_json": json.dumps(env, ensure_ascii=False),
            "url": url[:1000],
            "enabled": bool(values.get("enabled", True)),
        }

    def serialize(self, row: MCPServer) -> dict:
        try:
            args = json.loads(row.args_json or "[]")
        except ValueError:
            args = []
        try:
            env = json.loads(row.env_json or "{}")
        except ValueError:
            env = {}
        try:
            tools = json.loads(row.tools_json or "[]")
        except ValueError:
            tools = []
        if not row.enabled:
            status = "disabled"
        else:
            status = row.status or "unchecked"
        return {
            "id": row.id,
            "name": row.name,
            "label": row.label,
            "transport": row.transport,
            "command": row.command,
            "args": args,
            "cwd": row.cwd,
            "env": env,
            "url": row.url,
            "enabled": row.enabled,
            "status": status,
            "last_error": row.last_error,
            "tools": tools,
            "created_at": row.created_at.isoformat() + "Z",
            "updated_at": row.updated_at.isoformat() + "Z",
        }

    def _env(self, extra: dict) -> dict:
        env = {key: value for key, value in os.environ.items()
               if key in BASE_ENV_KEYS or key.startswith("LC_")}
        env.update({str(k): str(v) for k, v in (extra or {}).items()})
        env.setdefault("PYTHONIOENCODING", "utf-8")
        env.setdefault("PYTHONUNBUFFERED", "1")
        # 本机 MCP 之间还走 HTTP 的（infomcp 的 serve）不该被用户代理挡住；外链下载仍按代理设置走。
        bypass = [item for item in env.get("NO_PROXY", "").split(",") if item]
        for host in ("127.0.0.1", "localhost", "::1"):
            if host not in bypass:
                bypass.append(host)
        env["NO_PROXY"] = ",".join(bypass)
        return env

    def _config(self, server_id: str) -> dict:
        with self.sessions() as session:
            row = self._row(session, server_id)
            if not row.enabled:
                raise McpClientError("这个 MCP 服务已停用。")
            try:
                args = json.loads(row.args_json or "[]")
                env = json.loads(row.env_json or "{}")
            except ValueError as exc:
                raise McpClientError("MCP 服务的参数或环境变量不是有效 JSON。") from exc
            return {
                "id": row.id,
                "name": row.name,
                "transport": row.transport,
                "command": row.command,
                "args": args,
                "cwd": row.cwd,
                "env": env,
                "url": row.url,
            }

    @asynccontextmanager
    async def _session(self, config: dict) -> AsyncIterator[ClientSession]:
        if not MCP_AVAILABLE:
            raise McpClientError("缺少 mcp 依赖，请先在 Twin 的 venv 安装 mcp>=2.3,<3。")
        if config["transport"] == "http":
            async with streamable_http_client(config["url"]) as (read, write):
                async with ClientSession(read, write) as session:
                    await session.initialize()
                    yield session
            return
        parameters = StdioServerParameters(
            command=config["command"],
            args=config["args"],
            cwd=config["cwd"] or None,
            env=self._env(config["env"]),
        )
        async with stdio_client(parameters) as (read, write):
            async with ClientSession(read, write) as session:
                await session.initialize()
                yield session

    def _mark(self, server_id: str, status: str, error: str | None = None,
              tools: List[dict] | None = None) -> None:
        with self.sessions() as session:
            row = self._row(session, server_id)
            row.status = status
            row.last_error = error
            if tools is not None:
                row.tools_json = json.dumps(tools, ensure_ascii=False)
            session.commit()

    async def test(self, server_id: str, timeout: float = 45.0) -> dict:
        config = self._config(server_id)
        try:
            tools = await asyncio.wait_for(self._list_tools(config), timeout=timeout)
        except Exception as exc:
            error = self._fault(exc)
            self._mark(server_id, "error", error)
            raise McpClientError(error) from exc
        self._mark(server_id, "ready", None, tools)
        return self.get(server_id)

    async def call_named(self, name: str, tool: str, arguments: dict,
                         timeout: float = 300.0) -> dict:
        server = self.get_by_name(name)
        return await self.call(server["id"], tool, arguments, timeout=timeout)

    async def call(self, server_id: str, tool: str, arguments: dict,
                   timeout: float = 300.0) -> dict:
        if not isinstance(arguments, dict):
            raise McpClientError("工具参数必须是 JSON 对象。")
        config = self._config(server_id)
        try:
            async def invoke():
                async with self._session(config) as client:
                    return await client.call_tool(tool, arguments)
            result = await asyncio.wait_for(invoke(), timeout=timeout)
        except Exception as exc:
            error = self._fault(exc)
            self._mark(server_id, "error", error)
            raise McpClientError(error) from exc
        self._mark(server_id, "ready", None)
        return {
            "ok": not result.is_error,
            "server": config["name"],
            "tool": tool,
            "result": self._result_payload(result),
        }

    async def _list_tools(self, config: dict) -> List[dict]:
        async with self._session(config) as client:
            result = await client.list_tools()
        tools = []
        for tool in result.tools:
            tools.append({
                "name": tool.name,
                "title": tool.title or "",
                "description": tool.description or "",
                "input_schema": tool.input_schema or {},
                "output_schema": tool.output_schema or {},
            })
        return tools

    @staticmethod
    def _result_payload(result) -> Any:
        if result.structured_content is not None:
            return result.structured_content
        texts = [item.text for item in result.content if getattr(item, "text", None)]
        if not texts:
            return {"content": [], "is_error": bool(result.is_error)}
        values = []
        for text in texts:
            try:
                values.append(json.loads(text))
            except ValueError:
                values.append(text)
        return values[0] if len(values) == 1 else values

    @staticmethod
    def _fault(exc: Exception) -> str:
        if isinstance(exc, asyncio.TimeoutError):
            return "MCP 服务连接或调用超时。"
        text = str(exc).strip() or exc.__class__.__name__
        return text[:500]
