import os
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.asyncio
async def test_twin_mcp_server_lists_its_tools():
    mcp = pytest.importorskip("mcp")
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
            "task_list", "tools_list",
            "creation_list", "creation_tag", "creation_metrics"} <= names
