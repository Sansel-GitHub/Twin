import json
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.asyncio
async def test_twin_mcp_server_lists_its_tools():
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "twin.mcp_server"],
        cwd=ROOT,
        env={**os.environ, "TWIN_MCP_BASE_URL": "http://127.0.0.1:9"},
    )
    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            result = await session.list_tools()
    names = {tool.name for tool in result.tools}
    assert {"twin_health", "content_list", "content_get",
            "content_analyze", "skills_list", "skill_run", "skill_result",
            "collections_list", "collection_items", "collection_tag",
            "task_list",
            "creation_list", "creation_tag", "creation_metrics"} <= names


def _payload(result):
    data = result.structured_content
    if isinstance(data, dict) and set(data) == {"result"}:
        data = data["result"]
    if data is not None:
        if isinstance(data, str):
            try:
                data = json.loads(data)
            except ValueError:
                pass
        return data
    # 返回 list 的工具会被 MCP 拆成多个 text 块；单块既可能是对象，也可能是一个数组。
    blocks = []
    for item in result.content:
        text = getattr(item, "text", None)
        if not text:
            continue
        try:
            blocks.append(json.loads(text))
        except ValueError:
            blocks.append(text)
    if len(blocks) == 1:
        return blocks[0]
    return blocks


def _items(value):
    """列表工具在 MCP 传输里可能被拆成单块；单元素时还原成列表再断言。"""
    return value if isinstance(value, list) else [value]


@asynccontextmanager
async def _mcp_session():
    """同进程的 MCP 会话：走真实协议与内存传输，便于测工具逻辑并统计覆盖率。"""
    import anyio
    from mcp import ClientSession
    from mcp.shared.memory import create_client_server_memory_streams

    from twin.mcp_server import build

    server = build()._lowlevel_server
    async with create_client_server_memory_streams() as (client_streams, server_streams):
        async with anyio.create_task_group() as task_group:
            task_group.start_soon(server.run, server_streams[0], server_streams[1],
                                  server.create_initialization_options())
            async with ClientSession(*client_streams) as session:
                await session.initialize()
                try:
                    yield session
                finally:
                    task_group.cancel_scope.cancel()


@pytest.fixture()
def live_twin(settings, monkeypatch):
    import threading
    import time

    import uvicorn

    # 关掉自动分析：冒烟测试要确定性地看 analysis 状态，而不是等 worker 抢跑。
    monkeypatch.setenv("TWIN_CONTENT_ANALYSIS", "0")
    from twin.main import create_app

    app = create_app(settings)
    seeded = app.state.content.add_text("这是一段用于 MCP 冒烟测试的正文。", title="MCP 冒烟内容")
    app.state.content.add_text("第二条内容，用来让列表工具返回多条。", title="MCP 冒烟内容二")
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    assert server.started, "Twin HTTP 服务没有启动"
    port = server.servers[0].sockets[0].getsockname()[1]
    try:
        yield {"base": f"http://127.0.0.1:{port}", "content_id": seeded["id"]}
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@pytest.mark.asyncio
async def test_every_mcp_tool_runs_against_a_live_twin(live_twin, monkeypatch):
    pytest.importorskip("mcp")
    import twin.mcp_server as mcp_server

    monkeypatch.setattr(mcp_server, "BASE_URL", live_twin["base"])
    content_id = live_twin["content_id"]
    async with _mcp_session() as session:
            health = _payload(await session.call_tool("twin_health", {}))
            assert health["status"] == "ok"
            assert health["models"]["local_chat"]

            listed = _items(_payload(await session.call_tool("content_list", {"limit": 5})))
            assert any(item["id"] == content_id for item in listed)

            got = _payload(await session.call_tool("content_get", {"content_id": content_id}))
            assert got["id"] == content_id
            assert "MCP 冒烟测试的正文" in got["text"]

            missing = _payload(await session.call_tool("content_get", {"content_id": "0" * 32}))
            assert "error" in missing and "404" in missing["error"]

            skills = _items(_payload(await session.call_tool("skills_list", {})))
            assert any(item["id"] == "content.traffic" for item in skills)

            run = _payload(await session.call_tool("skill_run", {
                "skill_id": "content.traffic", "text": "一段要分析的正文", "title": "冒烟",
            }))
            assert run["type"] == "skill.run" and run["id"]

            result = _payload(await session.call_tool("skill_result", {"task_id": run["id"]}))
            assert result["id"] == run["id"]
            assert result["status"] in {"queued", "running", "failed", "retrying"}

            collections = _items(_payload(await session.call_tool("collections_list", {})))
            assert {item["key"] for item in collections} >= {"creation", "draft"}

            tagged = _payload(await session.call_tool("collection_tag", {
                "content_id": content_id, "key": "creation", "add": True,
            }))
            assert "error" not in tagged
            items = _payload(await session.call_tool("collection_items", {"key": "creation"}))
            assert any(item["id"] == content_id for item in items["items"])

            assert "error" not in _payload(await session.call_tool("creation_tag", {
                "content_id": content_id, "tag": "我的创作",
            }))
            assert "error" not in _payload(await session.call_tool("creation_metrics", {
                "content_id": content_id, "views": 1200, "likes": 30, "favorites": 5, "comments": 5,
            }))

            creation = _payload(await session.call_tool("creation_list", {"sort": "views"}))
            item = next(entry for entry in creation["items"] if entry["id"] == content_id)
            assert item["creation"]["views"] == 1200
            assert item["creation"]["engagement_rate"] > 0

            analyze = _payload(await session.call_tool("content_analyze", {"content_id": content_id}))
            assert analyze["analysis"]["status"] in {"pending", "running"}

            tasks = _items(_payload(await session.call_tool("task_list", {"limit": 10})))
            assert any(task["id"] == run["id"] for task in tasks)


@pytest.mark.asyncio
async def test_mcp_server_reports_unreachable_twin_instead_of_crashing():
    pytest.importorskip("mcp")
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    parameters = StdioServerParameters(
        command=sys.executable,
        args=["-m", "twin.mcp_server"],
        cwd=ROOT,
        env={**os.environ, "TWIN_MCP_BASE_URL": "http://127.0.0.1:9"},
    )
    async with stdio_client(parameters) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            health = _payload(await session.call_tool("twin_health", {}))
    assert "error" in health
    assert "无法连接 Twin" in health["error"]


@pytest.mark.asyncio
async def test_mcp_tools_report_connection_errors(monkeypatch):
    pytest.importorskip("mcp")
    import twin.mcp_server as mcp_server

    monkeypatch.setattr(mcp_server, "BASE_URL", "http://127.0.0.1:9")
    async with _mcp_session() as session:
        health = _payload(await session.call_tool("twin_health", {}))
    assert "error" in health
    assert "无法连接 Twin" in health["error"]


@pytest.mark.asyncio
async def test_mcp_tools_report_http_error_bodies(monkeypatch):
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    class FailingTwin(BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(500)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"upstream exploded")

        def log_message(self, *args):
            return

    server = HTTPServer(("127.0.0.1", 0), FailingTwin)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        import twin.mcp_server as mcp_server

        monkeypatch.setattr(mcp_server, "BASE_URL", f"http://127.0.0.1:{server.server_port}")
        async with _mcp_session() as session:
            health = _payload(await session.call_tool("twin_health", {}))
    finally:
        server.shutdown()
        thread.join(timeout=5)
    assert health["error"] == "Twin 返回 HTTP 500"
    assert "upstream exploded" in str(health["detail"])
