import asyncio
import time

import pytest
from lark_oapi.scene.registration.errors import AppExpiredError

from twin import db
from twin.connectors.credentials import CredentialStore
from twin.feishu.client import FeishuClient
from twin.models import ConnectorCredential


def test_credentials_are_encrypted_at_rest(settings):
    db.init_engine(settings.db_url)
    db.create_all()
    store = CredentialStore(db.SessionLocal, settings.data_dir)
    store.save("cli_test", "super-secret-value", "ou_owner")

    loaded = store.load()
    assert loaded is not None
    assert (loaded.app_id, loaded.app_secret, loaded.owner_open_id) == (
        "cli_test", "super-secret-value", "ou_owner")

    with db.new_session() as session:
        row = session.get(ConnectorCredential, "feishu")
        assert row is not None
        assert "super-secret-value" not in row.secret_enc
        assert row.app_id == "cli_test"

    assert store.key_path.is_file()
    assert oct(store.key_path.stat().st_mode & 0o777) == "0o600"


def test_feishu_client_picks_up_credentials_saved_while_running():
    class Saved:
        app_id = "cli_live"
        app_secret = "secret-live"

    current = {"value": None}
    client = FeishuClient("", "", credentials=lambda: current["value"])
    assert client.configured is False
    current["value"] = Saved()
    assert client.configured is True
    assert (client.app_id, client.secret) == ("cli_live", "secret-live")
    asyncio.run(client.close())


def _creation_doubles(monkeypatch, register):
    import twin.feishu.register as module

    monkeypatch.setattr(module.lark, "aregister_app", register)


    async def verify(app_id, app_secret, owner_open_id):
        assert app_secret == "feishu-secret"
        return "Twin 机器人", []

    monkeypatch.setattr(module, "verify_credentials", verify)


def _wait_registration(client, session_id):
    deadline = time.monotonic() + 8
    state = {}
    while time.monotonic() < deadline:
        state = client.get(f"/api/connectors/feishu/register/{session_id}").json()
        if state["status"] in {"created", "error"}:
            return state
        time.sleep(0.05)
    pytest.fail(f"registration did not finish: {state}")


def test_scan_registration_saves_credentials_without_leaking_secret(authenticated, settings, monkeypatch):
    async def fake_register(**kwargs):
        kwargs["on_qr_code"]({"url": "https://open.feishu.cn/page/launcher?user_code=ABCD",
                              "expire_in": 600})
        return {"client_id": "cli_fake", "client_secret": "feishu-secret",
                "user_info": {"open_id": "ou_scanned"}}

    _creation_doubles(monkeypatch, fake_register)
    client = authenticated
    started = client.post("/api/connectors/feishu/register")
    assert started.status_code == 200, started.text
    body = started.json()
    assert body["session_id"]
    assert "<svg" in body["qr_svg"]
    assert "feishu-secret" not in started.text

    state = _wait_registration(client, body["session_id"])
    assert state["status"] == "created", state
    assert state["app_id"] == "cli_fake"
    assert state["restart"]["auto_reload"] is True
    assert "feishu-secret" not in str(state)

    status = client.get("/api/connectors/feishu/status").json()
    assert status["configured"] is True
    assert status["owner_open_id"] == "ou_scanned"
    assert client.app.state.settings.feishu_app_id == "cli_fake"
    assert client.app.state.settings.feishu_owner_open_id == "ou_scanned"

    stored = client.app.state.credentials.load()
    assert stored.app_secret == "feishu-secret"

    assert client.delete("/api/connectors/feishu").status_code == 200
    assert client.get("/api/connectors/feishu/status").json()["configured"] is False


def test_expired_qr_is_reported(authenticated, monkeypatch):
    async def fake_register(**kwargs):
        raise AppExpiredError("expired_token", "expired")

    _creation_doubles(monkeypatch, fake_register)
    client = authenticated
    body = client.post("/api/connectors/feishu/register").json()
    state = _wait_registration(client, body["session_id"])
    assert state["status"] == "error"
    assert "过期" in state["message"]
    assert client.get("/api/connectors/feishu/status").json()["configured"] is False


def test_setup_page_is_owner_only(client, settings):
    response = client.get("/setup")
    assert response.status_code == 403
    settings.tools_token = "test-tools-token"
    client.headers.update({"Authorization": "Bearer test-tools-token"})
    page = client.get("/setup")
    assert page.status_code == 200
    assert "生成飞书二维码" in page.text
    assert 'href="/setup" aria-current="page"' in page.text


def test_registration_requests_the_full_agent_permission_set():
    from twin.feishu.register import ADDONS

    scopes = set(ADDONS["scopes"]["tenant"])
    assert {"im:message:readonly", "im:resource", "docx:document", "drive:drive"} <= scopes
    assert "application:application:self_manage" in scopes
    assert len(scopes) >= 30
    assert "im.message.receive_v1" in ADDONS["events"]["items"]["tenant"]
    assert ADDONS["callbacks"]["items"] == ["card.action.trigger"]


def test_permission_errors_include_the_feishu_message():
    import httpx

    from twin.feishu.client import FeishuError, response_data

    response = httpx.Response(400, json={
        "code": 99991672,
        "msg": "Access denied. One of the following scopes is required: [im:message:readonly]",
    })
    with pytest.raises(FeishuError) as info:
        response_data(response, "Feishu attachment download")
    assert "im:message:readonly" in str(info.value)


def test_cleared_credentials_stay_cleared(settings):
    db.init_engine(settings.db_url)
    db.create_all()
    store = CredentialStore(db.SessionLocal, settings.data_dir)
    store.save("cli_saved", "secret", "ou_owner")
    store.clear()
    stored = store.load()
    assert stored is not None
    assert stored.configured is False


def test_repair_updates_existing_app_without_new_secret(authenticated, monkeypatch):
    client = authenticated
    client.app.state.credentials.save("cli_existing", "existing-secret", "ou_owner")

    async def fake_register(**kwargs):
        assert kwargs["app_id"] == "cli_existing"
        kwargs["on_qr_code"]({"url": "https://open.feishu.cn/page/launcher?user_code=REPAIR",
                              "expire_in": 600})
        return {"client_id": "cli_existing"}

    seen = {}

    async def verify(app_id, app_secret, owner_open_id):
        seen["secret"] = app_secret
        return "Twin 机器人", []

    import twin.feishu.register as module

    monkeypatch.setattr(module.lark, "aregister_app", fake_register)
    monkeypatch.setattr(module, "verify_credentials", verify)


    started = client.post("/api/connectors/feishu/repair")
    assert started.status_code == 200, started.text
    state = _wait_registration(client, started.json()["session_id"])
    assert state["status"] == "created", state
    assert state["mode"] == "repair"
    assert seen["secret"] == "existing-secret"
    assert client.app.state.credentials.load().app_secret == "existing-secret"


def test_repair_requires_a_connected_app(authenticated):
    assert authenticated.post("/api/connectors/feishu/repair").status_code == 409


def test_connector_supervisor_is_single_instance(settings):
    import fcntl

    from twin.feishu.__main__ import supervisor

    settings.ensure_dirs()
    lock_path = settings.data_dir / ".feishu-supervisor.lock"
    with lock_path.open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert supervisor(settings) == 0


def test_connector_serve_requires_credentials(settings):
    from twin.feishu.__main__ import serve

    assert serve(settings) == 2
