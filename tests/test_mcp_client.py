import sys

import pytest


@pytest.fixture
def authenticated(client, settings):
    settings.tools_token = "test-tools-token"
    client.headers.update({"Authorization": "Bearer test-tools-token"})
    return client


def test_external_mcp_server_can_be_added_tested_and_called(authenticated, tmp_path):
    pytest.importorskip("mcp")
    script = tmp_path / "fake_mcp.py"
    script.write_text(
        """
from mcp.server.mcpserver import MCPServer

mcp = MCPServer("fake")

@mcp.tool()
def echo(text: str) -> dict:
    \"\"\"Echo text back.\"\"\"
    return {"echo": text}

mcp.run()
""",
        encoding="utf-8",
    )
    response = authenticated.post("/api/mcp/servers", json={
        "name": "fake",
        "label": "Fake MCP",
        "transport": "stdio",
        "command": sys.executable,
        "args": [str(script)],
        "cwd": str(tmp_path),
        "env": {},
        "enabled": True,
    })
    assert response.status_code == 201, response.text
    server = response.json()
    assert server["status"] == "unchecked"

    tested = authenticated.post(f"/api/mcp/servers/{server['id']}/test")
    assert tested.status_code == 200, tested.text
    body = tested.json()
    assert body["status"] == "ready"
    assert [tool["name"] for tool in body["tools"]] == ["echo"]

    called = authenticated.post(f"/api/mcp/servers/{server['id']}/call",
                                json={"tool": "echo", "arguments": {"text": "你好"}})
    assert called.status_code == 200, called.text
    payload = called.json()
    assert payload["ok"] is True
    assert payload["result"] == {"echo": "你好"}

    listed = authenticated.get("/api/mcp/servers").json()
    assert [item["name"] for item in listed] == ["fake"]
    assert authenticated.delete(f"/api/mcp/servers/{server['id']}").status_code == 200
    assert authenticated.get("/api/mcp/servers").json() == []
