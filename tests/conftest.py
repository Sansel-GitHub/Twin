import pytest
from fastapi.testclient import TestClient

from twin.config import Settings


@pytest.fixture(autouse=True)
def _clean_installer_env(monkeypatch):
    """开发者本机 .env 里有真实的 MCP 路径，别让它漏进用例。"""
    for prefix in ("INFOMCP", "DOUYIN", "XINFO"):
        monkeypatch.delenv(f"TWIN_{prefix}_PYTHON", raising=False)
        monkeypatch.delenv(f"TWIN_{prefix}_CWD", raising=False)


@pytest.fixture()
def settings(tmp_path):
    return Settings(
        data_dir=tmp_path,
        db_url="sqlite:///%s" % (tmp_path / "test.db"),
        qdrant_path=tmp_path / "qdrant",
        qdrant_enabled=False,
        gateway_base_url="http://127.0.0.1:9",
        gateway_api_key="",
        local_chat_model="local-chat",
        local_embed_model="local-embed",
        cloud_chat_model="cloud-chat",
        feishu_supervisor=False,
    )


@pytest.fixture()
def client(settings):
    from twin.main import create_app

    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture()
def authenticated(client, settings):
    settings.tools_token = "test-tools-token"
    client.headers.update({"Authorization": "Bearer test-tools-token"})
    return client
