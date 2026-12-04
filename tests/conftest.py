import pytest
from fastapi.testclient import TestClient

from twin.config import Settings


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
    )


@pytest.fixture()
def client(settings):
    from twin.main import create_app

    app = create_app(settings)
    with TestClient(app) as test_client:
        yield test_client
