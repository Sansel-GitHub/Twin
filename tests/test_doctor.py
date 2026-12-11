import re
from io import StringIO
from pathlib import Path

from twin import doctor
from twin.config import (
    DEFAULT_LOCAL_CHAT_MODEL,
    DEFAULT_LOCAL_EMBED_MODEL,
    DEFAULT_LOCAL_MODEL_BASE_URL,
)

ROOT = Path(__file__).resolve().parents[1]


def named(checks, name):
    return next(check for check in checks if check.name == name)


def test_all_green_when_service_has_both_models(settings):
    checks = doctor.run_checks(
        settings,
        models=lambda url, key: [DEFAULT_LOCAL_CHAT_MODEL, DEFAULT_LOCAL_EMBED_MODEL],
        status=lambda url: {},
        which=lambda name: "/usr/bin/" + name,
    )
    assert named(checks, "本地模型服务").status == doctor.OK
    assert named(checks, "聊天模型").status == doctor.OK
    assert named(checks, "向量模型").status == doctor.OK
    assert named(checks, "Twin 服务").status == doctor.OK
    assert doctor.exit_code(checks) == 0


def test_missing_chat_model_fails_with_pull_hint(settings):
    checks = doctor.run_checks(
        settings,
        models=lambda url, key: [DEFAULT_LOCAL_EMBED_MODEL],
        status=lambda url: None,
        which=lambda name: None,
    )
    chat = named(checks, "聊天模型")
    assert chat.status == doctor.FAIL
    assert f"ollama pull {DEFAULT_LOCAL_CHAT_MODEL}" in chat.hint
    assert named(checks, "向量模型").status == doctor.OK
    assert doctor.exit_code(checks) == 1


def test_unreachable_model_service_explains_how_to_start_it(settings):
    def offline(url, key):
        raise doctor.ProbeError("连接被拒绝")

    checks = doctor.run_checks(settings, models=offline, status=lambda url: None,
                               which=lambda name: "/usr/bin/ffmpeg")
    service = named(checks, "本地模型服务")
    assert service.status == doctor.FAIL
    assert service.detail == f"{DEFAULT_LOCAL_MODEL_BASE_URL} 连不上（连接被拒绝）"
    assert "ollama serve" in service.hint
    assert not any(check.name == "聊天模型" for check in checks)


def test_render_summarises_without_shouting_when_green(settings):
    checks = doctor.run_checks(
        settings,
        models=lambda url, key: [DEFAULT_LOCAL_CHAT_MODEL, DEFAULT_LOCAL_EMBED_MODEL],
        status=lambda url: {},
        which=lambda name: "/usr/bin/ffmpeg",
    )
    buffer = StringIO()
    doctor.render(checks, buffer)
    output = buffer.getvalue()
    assert "通过" in output
    assert "失败" not in output


def test_infomcp_paths_are_checked_not_assumed(tmp_path):
    python = tmp_path / "python"
    python.write_text("", encoding="utf-8")
    assert doctor.check_infomcp(str(python), str(tmp_path)).status == doctor.OK
    assert doctor.check_infomcp(str(python), str(tmp_path / "missing")).status == doctor.WARN
    assert doctor.check_infomcp("", "").status == doctor.INFO


def test_env_example_matches_code_defaults():
    """三处默认值必须一致：config.py、.env.example、install.sh。新用户复制模板就得能跑。"""
    values = {}
    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        if line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        values[key.strip()] = value.strip()
    assert values["TWIN_LOCAL_MODEL_BASE_URL"] == DEFAULT_LOCAL_MODEL_BASE_URL
    assert values["TWIN_LOCAL_CHAT_MODEL"] == DEFAULT_LOCAL_CHAT_MODEL
    assert values["TWIN_LOCAL_CHAT_UPSTREAM_MODEL"] == DEFAULT_LOCAL_CHAT_MODEL
    assert values["TWIN_LOCAL_EMBED_MODEL"] == DEFAULT_LOCAL_EMBED_MODEL
    assert values["TWIN_LOCAL_EMBED_UPSTREAM_MODEL"] == DEFAULT_LOCAL_EMBED_MODEL

    script = (ROOT / "install.sh").read_text(encoding="utf-8")
    assert re.search(r'^MODEL="%s"' % re.escape(DEFAULT_LOCAL_CHAT_MODEL), script, re.M)
    assert re.search(r'^EMBED_MODEL="%s"' % re.escape(DEFAULT_LOCAL_EMBED_MODEL), script, re.M)
    assert re.search(r'^BASE_URL="%s"' % re.escape(DEFAULT_LOCAL_MODEL_BASE_URL), script, re.M)


def test_cloud_key_saved_in_admin_ui_counts_as_configured(settings):
    """密钥可能只存在 gateway-registry.json（管理页保存），自检不能只读环境变量。"""
    from twin.gateway_catalog import GatewayCatalog

    GatewayCatalog(settings).put_provider("deepseek", "DeepSeek", "https://api.deepseek.com/v1", True, "sk-test")
    providers, _ = GatewayCatalog(settings).snapshot()
    assert doctor.check_cloud(providers["deepseek"]).status == doctor.OK


def test_cloud_profile_demands_a_cloud_key_and_skips_the_local_probe(settings):
    settings.model_profile = "cloud"
    settings.deepseek_api_key = ""
    checks = doctor.run_checks(settings, status=lambda url: None, which=lambda name: None)
    assert named(checks, "DeepSeek").status == doctor.FAIL
    assert not any(check.name == "本地模型服务" for check in checks)
    assert doctor.exit_code(checks) == 1


def test_proxy_check_explains_a_dead_proxy(monkeypatch):
    for name in doctor.PROXY_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")
    dead = doctor.check_proxy(connect=lambda host, port: False)
    assert dead.status == doctor.WARN
    assert "unset" in dead.hint
    alive = doctor.check_proxy(connect=lambda host, port: True)
    assert alive.status == doctor.OK


def test_running_service_with_stale_code_is_flagged(settings):
    checks = doctor.run_checks(settings, models=lambda url, key: ["x"], status=lambda url: {
        "modules": {"twin/doctor.py": 1.0}}, which=lambda name: None)
    check = named(checks, "Twin 服务")
    assert check.status == doctor.WARN
    assert "旧代码" in check.detail
    assert "twin.service restart" in check.hint


def test_service_from_another_checkout_is_not_called_stale(settings):
    """一台机器上可能有多个 checkout：端口上那个不是旧代码，是别人家的进程。"""
    checks = doctor.run_checks(settings, models=lambda url, key: ["x"], status=lambda url: {
        "root": "/tmp/somewhere-else", "modules": {"twin/doctor.py": 1.0}}, which=lambda name: None)
    check = named(checks, "Twin 服务")
    assert check.status == doctor.INFO
    assert "另一个目录" in check.detail
    assert "旧代码" not in check.detail


def test_check_twin_probes_the_given_port(monkeypatch):
    monkeypatch.delenv("TWIN_MCP_BASE_URL", raising=False)
    seen = []
    doctor.check_twin(status=lambda url: seen.append(url), port=2350)
    assert seen == ["http://127.0.0.1:2350"]


def test_fresh_service_is_not_flagged(settings):
    from datetime import datetime, timezone

    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    checks = doctor.run_checks(settings, models=lambda url, key: ["x"], status=lambda url: {
        "started_at": now, "modules": {}}, which=lambda name: None)
    assert named(checks, "Twin 服务").status == doctor.OK


def test_infomcp_registered_in_db_counts_as_configured(settings, monkeypatch):
    """install.sh 写环境变量只是其中一种登记方式，/mcp 页配置的老机器不能被报成未配置。"""
    import sqlite3

    monkeypatch.delenv("TWIN_INFOMCP_PYTHON", raising=False)
    monkeypatch.delenv("TWIN_INFOMCP_CWD", raising=False)

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(settings.data_dir / "twin.db") as connection:
        connection.execute("create table mcp_servers (name text primary key)")
        connection.execute("insert into mcp_servers (name) values ('infomcp')")
    checks = doctor.run_checks(settings, models=lambda url, key: ["x"], status=lambda url: {},
                               which=lambda name: None)
    check = named(checks, "infomcp")
    assert check.status == doctor.OK
    assert "已在 /mcp 页登记" in check.detail


def test_mcp_server_pointing_at_a_deleted_path_is_flagged(settings):
    """目录被删掉后每次转写都报 No such file or directory，自检要当场说出来。"""
    import sqlite3

    settings.data_dir.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(settings.data_dir / "twin.db") as connection:
        connection.execute(
            "create table mcp_servers (name text, transport text, command text, cwd text)")
        connection.execute("insert into mcp_servers values ('douyin', 'stdio', '/nope/python', '/nope')")
        connection.execute("insert into mcp_servers values ('http-one', 'http', '', '')")
    check = doctor.check_mcp_paths(settings)
    assert check is not None
    assert check.status == doctor.WARN
    assert "douyin" in check.detail
    assert "http-one" not in check.detail
