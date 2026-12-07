"""Twin MCP stdio 服务：把 Twin 的内容与任务能力暴露给 DSH 等 MCP 客户端。

这个进程本身不跑模型、不碰数据库，只调用 Twin 的本机 HTTP API。
"""

import logging
import os
import sys
from typing import Any, Optional
from urllib.parse import quote

import httpx

from twin.mcp_catalog import MCP_INSTRUCTIONS, MCP_SERVER_NAME, MCP_SERVER_TITLE

BASE_URL = os.getenv("TWIN_MCP_BASE_URL", "http://127.0.0.1:2345").rstrip("/")
TOKEN = os.getenv("TWIN_TOOLS_TOKEN", "")
TIMEOUT = 60.0
log = logging.getLogger("twin.mcp")


def _headers() -> dict:
    return {"Authorization": f"Bearer {TOKEN}"} if TOKEN else {}


def _request(method: str, path: str, **kwargs):
    try:
        with httpx.Client(base_url=BASE_URL, timeout=TIMEOUT, headers=_headers()) as client:
            response = client.request(method, path, **kwargs)
    except httpx.HTTPError as exc:
        return {"error": "无法连接 Twin，请确认服务在运行。", "detail": str(exc)[:300]}
    if response.status_code >= 400:
        try:
            detail = response.json()
        except ValueError:
            detail = response.text[:500]
        return {"error": f"Twin 返回 HTTP {response.status_code}", "detail": detail}
    content_type = response.headers.get("content-type", "")
    if "application/json" in content_type:
        return response.json()
    return response.text


def build():
    from mcp.server.mcpserver import MCPServer

    mcp = MCPServer(MCP_SERVER_NAME, title=MCP_SERVER_TITLE, instructions=MCP_INSTRUCTIONS)

    @mcp.tool()
    def twin_health() -> dict:
        """检查 Twin 服务是否在线，返回版本、网关模式和模型配置。"""
        return _request("GET", "/healthz")

    @mcp.tool()
    def content_list(limit: int = 20, include_creation: bool = False) -> list:
        """列出内容管理里的本机文字（录音、视频链接、图片 OCR）。

        limit 取 1 到 100，默认 20；默认只列未归类内容，
        include_creation=true 时连同我的创作 / 草稿灵感一起返回。
        """
        data = _request("GET", "/api/content", params={"include_creation": include_creation})
        if not isinstance(data, list):
            return [data]
        return data[:max(1, min(limit, 100))]

    @mcp.tool()
    def content_get(content_id: str, include_text: bool = True) -> dict:
        """按内容 ID 读取一条内容的完整信息。

        include_text=true 时同时返回逐字稿/OCR 全文；内容 ID 来自 content_list。
        """
        item = _request("GET", f"/api/content/{quote(content_id)}")
        if isinstance(item, dict) and "error" not in item and include_text:
            text = _request("GET", f"/api/content/{quote(content_id)}/text")
            if isinstance(text, str):
                item["text"] = text
        return item

    @mcp.tool()
    def content_analyze(content_id: str) -> dict:
        """按内容 ID 重新排队本地千问流量分析。

        这是异步操作，返回 pending/running 后，稍后用 content_get 查看分析结果。
        """
        return _request("POST", f"/api/content/{quote(content_id)}/analyze")

    @mcp.tool()
    def skills_list() -> list:
        """列出 Twin 已注册的 Skill：判断方法、版本、输入/输出字段和可用状态。"""
        data = _request("GET", "/api/skills")
        if not isinstance(data, list):
            return [data]
        return data

    @mcp.tool()
    def skill_run(skill_id: str, text: str, title: str = "", source_url: str = "") -> dict:
        """用指定 Skill 分析一段文字，返回异步任务；用 skill_result 取结果。

        text 是要分析的正文；title/source_url 可选，会作为来源信息传给 Skill。
        """
        inputs = {}
        if title:
            inputs["title"] = title
        if source_url:
            inputs["source_url"] = source_url
        return _request("POST", f"/api/skills/{quote(skill_id)}/run",
                        json={"text": text, "input": inputs})

    @mcp.tool()
    def skill_result(task_id: str) -> dict:
        """读取一次 Skill 运行的状态、输出和产物。"""
        return _request("GET", f"/api/skills/tasks/{quote(task_id)}")

    @mcp.tool()
    def collections_list() -> list:
        """列出内容集合（我的创作 / 草稿灵感）及各自的内容数量。"""
        data = _request("GET", "/api/collections")
        if not isinstance(data, list):
            return [data]
        return data

    @mcp.tool()
    def collection_items(key: str) -> dict:
        """读取一个集合里的内容与汇总数据。

        key 来自 collections_list，例如 creation（我的创作）或 draft（草稿灵感）。
        """
        return _request("GET", f"/api/collections/{quote(key)}")

    @mcp.tool()
    def collection_tag(content_id: str, key: str, add: bool = True) -> dict:
        """把一条内容加入或移出一个集合。

        add=true 加入，add=false 移出；不会删除内容本身。
        """
        method = "POST" if add else "DELETE"
        return _request(method, f"/api/content/{quote(content_id)}/collections/{quote(key)}")

    @mcp.tool()
    def task_list(status: str = "", limit: int = 20) -> list:
        """列出 Twin 最近任务，可按 queued/running/succeeded/failed 过滤。"""
        params: dict[str, Any] = {"limit": max(1, min(limit, 200))}
        if status:
            params["status"] = status
        data = _request("GET", "/api/tasks", params=params)
        if not isinstance(data, list):
            return [data]
        return data

    @mcp.tool()
    def tools_list() -> list:
        """列出 Twin 已注册的本地工具、版本、可用状态和允许的调用方。"""
        data = _request("GET", "/api/tools")
        if not isinstance(data, list):
            return [data]
        return data

    @mcp.tool()
    def creation_list(sort: str = "published") -> dict:
        """列出「我的创作」集合的内容、平台数据与互动率。

        sort 取 published / views / engagement；返回 summary 与 items。
        """
        return _request("GET", "/api/collections/creation", params={"sort": sort})

    @mcp.tool()
    def creation_tag(content_id: str, tag: str = "我的创作") -> dict:
        """给一条内容打「我的创作」「草稿灵感」或其它标签。"""
        return _request("POST", f"/api/content/{quote(content_id)}/tags", json={"tag": tag})

    @mcp.tool()
    def creation_metrics(content_id: str, views: Optional[int] = None, likes: Optional[int] = None,
                         favorites: Optional[int] = None, comments: Optional[int] = None,
                         published_at: str = "") -> dict:
        """补录一条创作内容的平台数据；published_at 可传 ISO 时间字符串。"""
        body = {"views": views, "likes": likes, "favorites": favorites,
                "comments": comments, "published_at": published_at or None}
        body = {key: value for key, value in body.items() if value is not None}
        return _request("PUT", f"/api/content/{quote(content_id)}/metrics", json=body)

    return mcp


def run() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stderr,
                        format="[twin.mcp] %(message)s")
    try:
        server = build()
    except ModuleNotFoundError as exc:
        print("缺少 mcp 依赖。请在 Twin 的 Python 环境执行："
              ".venv/bin/python -m pip install 'mcp>=2.3,<3'", file=sys.stderr)
        raise SystemExit(1) from exc
    log.info("Twin MCP server (stdio) -> %s", BASE_URL)
    server.run()


if __name__ == "__main__":
    run()
