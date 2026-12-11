import sys

from fastapi.testclient import TestClient

from twin.main import create_app

AUTH = {"Authorization": "Bearer test-tools-token"}



def start(settings):
    settings.tools_token = "test-tools-token"
    return TestClient(create_app(settings), headers=AUTH)


def test_first_start_registers_infomcp_from_installer_env(settings, monkeypatch, tmp_path):
    monkeypatch.setenv("TWIN_INFOMCP_PYTHON", sys.executable)
    monkeypatch.setenv("TWIN_INFOMCP_CWD", str(tmp_path))
    with start(settings) as client:
        servers = client.get("/api/mcp/servers").json()
    assert [server["name"] for server in servers] == ["infomcp"]
    server = servers[0]
    assert server["command"] == sys.executable
    assert server["args"] == ["-m", "infomcp.mcp_server"]
    assert server["cwd"] == str(tmp_path)
    assert server["status"] == "unchecked"


def test_deleted_default_server_does_not_come_back(settings, monkeypatch, tmp_path):
    monkeypatch.setenv("TWIN_INFOMCP_PYTHON", sys.executable)
    monkeypatch.setenv("TWIN_INFOMCP_CWD", str(tmp_path))
    with start(settings) as client:
        created = client.get("/api/mcp/servers").json()
        assert client.delete(f"/api/mcp/servers/{created[0]['id']}").status_code == 200
    with start(settings) as client:
        assert client.get("/api/mcp/servers").json() == []


def test_nothing_is_seeded_without_installer_env(settings, monkeypatch):
    monkeypatch.delenv("TWIN_INFOMCP_PYTHON", raising=False)
    monkeypatch.delenv("TWIN_INFOMCP_CWD", raising=False)
    with start(settings) as client:
        assert client.get("/api/mcp/servers").json() == []


def test_stale_infomcp_path_is_skipped(settings, monkeypatch, tmp_path):
    monkeypatch.setenv("TWIN_INFOMCP_PYTHON", str(tmp_path / "missing-python"))
    monkeypatch.setenv("TWIN_INFOMCP_CWD", str(tmp_path))
    with start(settings) as client:
        assert client.get("/api/mcp/servers").json() == []


def test_all_bundled_mcp_servers_are_registered(settings, monkeypatch, tmp_path):
    for prefix in ("INFOMCP", "DOUYIN", "XINFO"):
        monkeypatch.setenv(f"TWIN_{prefix}_PYTHON", sys.executable)
        monkeypatch.setenv(f"TWIN_{prefix}_CWD", str(tmp_path))
    with start(settings) as client:
        servers = client.get("/api/mcp/servers").json()
    assert [server["name"] for server in servers] == ["infomcp", "douyin", "xinfo"]
    assert servers[1]["args"] == ["-m", "douyin_mcp.server"]
    assert servers[2]["args"] == ["-m", "xinfo.server"]


def test_mcp_child_env_bypasses_proxy_for_loopback(settings, monkeypatch):
    from twin.mcp_client import McpServerService

    monkeypatch.setenv("NO_PROXY", "example.com")
    env = McpServerService(None)._env({})
    hosts = env["NO_PROXY"].split(",")
    assert "example.com" in hosts
    assert {"127.0.0.1", "localhost"} <= set(hosts)


def test_default_server_pointing_at_a_deleted_path_is_repointed(settings, monkeypatch, tmp_path):
    """MCP 目录搬走后，数据库里那条旧路径会让每次转写都「No such file or directory」。"""
    old = tmp_path / "old-info-mcp"
    old.mkdir()
    monkeypatch.setenv("TWIN_INFOMCP_PYTHON", sys.executable)
    monkeypatch.setenv("TWIN_INFOMCP_CWD", str(old))
    with start(settings) as client:
        first = client.get("/api/mcp/servers").json()[0]
        assert first["cwd"] == str(old)

    import shutil

    shutil.rmtree(old)  # 目录真的不见了，才是线上那次 No such file or directory
    moved = tmp_path / "moved-info-mcp"
    moved.mkdir()
    monkeypatch.setenv("TWIN_INFOMCP_CWD", str(moved))
    with start(settings) as client:
        rows = client.get("/api/mcp/servers").json()
    assert [row["name"] for row in rows] == ["infomcp"]
    assert rows[0]["cwd"] == str(moved)
    assert rows[0]["command"] == sys.executable


def test_server_with_a_live_path_is_left_alone(settings, monkeypatch, tmp_path):
    monkeypatch.setenv("TWIN_INFOMCP_PYTHON", sys.executable)
    monkeypatch.setenv("TWIN_INFOMCP_CWD", str(tmp_path))
    with start(settings) as client:
        first = client.get("/api/mcp/servers").json()[0]
        client.put(f"/api/mcp/servers/{first['id']}", json={**first, "label": "我的转写"})
    with start(settings) as client:
        row = client.get("/api/mcp/servers").json()[0]
    assert row["label"] == "我的转写"
