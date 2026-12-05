import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from twin.tools.registry import ToolError, ToolRegistry

ROOT = Path(__file__).resolve().parents[1]
EXAMPLE = ROOT / "examples" / "tools" / "text-stats"
AUTH = {"Authorization": "Bearer test-tools-token"}


@pytest.fixture
def tool_client(client, settings):
    settings.tools_token = "test-tools-token"
    client.headers.update(AUTH)
    return client


def wait_for_task(client, task_id):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        response = client.get(f"/api/tools/tasks/{task_id}")
        assert response.status_code == 200
        task = response.json()
        if task["status"] in {"succeeded", "failed"}:
            return task
        time.sleep(0.03)
    pytest.fail(f"tool task {task_id} did not finish: {task}")


def package(tmp_path, script, *, tool_id, **manifest_fields):
    directory = tmp_path / tool_id
    directory.mkdir()
    manifest = {
        "schema_version": 1,
        "id": tool_id,
        "version": "1.0.0",
        "name": tool_id,
        "description": "Integration fixture",
        "entrypoint": "run.py",
        "input_schema": {"type": "object", "additionalProperties": False},
        "output_schema": {"type": "object"},
        **manifest_fields,
    }
    (directory / "tool.json").write_text(json.dumps(manifest))
    (directory / "run.py").write_text(script)
    return directory


def test_registry_updates_without_restarting_the_api(tool_client, settings):
    registry = ToolRegistry(settings.tools_dir)
    assert tool_client.get("/api/tools").json() == []
    assert "Tools 广场" in tool_client.get("/tools").text
    registry.install(EXAMPLE, False, ("workflow",))
    blocked = tool_client.post("/api/tools/run/text.stats", json={"input": {"text": "你好"}})
    assert blocked.status_code == 403

    registry.configure("text.stats", True, ("owner_api", "workflow"))
    tool = tool_client.get("/api/tools").json()[0]
    assert tool["status"] == "ready"
    assert "entrypoint" not in tool
    assert tool_client.post("/api/tools/run/text.stats", json={"input": {"text": 1}}).status_code == 422

    response = tool_client.post("/api/tools/run/text.stats", json={"input": {"text": "你好\nTwin"}})
    assert response.status_code == 202
    task_id = response.json()["id"]
    assert tool_client.post(f"/api/tasks/{task_id}/transition", json={"status": "succeeded"}).status_code == 409
    result = wait_for_task(tool_client, task_id)
    assert result["status"] == "succeeded"
    assert result["output"] == {"characters": 7, "lines": 2, "bytes": 11}

    registry.configure("text.stats", False)
    assert tool_client.get("/api/tools").json()[0]["status"] == "disabled"
    assert tool_client.post("/api/tools/run/text.stats", json={"input": {"text": "你好"}}).status_code == 409


def test_artifacts_can_be_uploaded_produced_and_reused(tool_client, settings, tmp_path):
    source = package(tmp_path, """
import json
import sys
from pathlib import Path

request = json.load(sys.stdin)
data = Path(request['files']['media']).read_bytes()
(Path(request['output_dir']) / 'result.txt').write_bytes(data + b'!')
print(json.dumps({'output': {'size': len(data)}, 'artifacts': {'result': 'result.txt'}}))
""", tool_id="test.filecopy", file_inputs=["media"])
    ToolRegistry(settings.tools_dir).install(source, True, ("owner_api",))
    uploaded = tool_client.post("/api/tools/artifacts?filename=clip.m4a", content=b"demo")
    assert uploaded.status_code == 201
    artifact_id = uploaded.json()["artifact_id"]
    wrong = tool_client.post("/api/tools/run/test.filecopy", json={"files": {"media": "/etc/hosts"}})
    assert wrong.status_code == 404

    for expected in (b"demo!", b"demo!!"):
        response = tool_client.post("/api/tools/run/test.filecopy", json={"files": {"media": artifact_id}})
        task = wait_for_task(tool_client, response.json()["id"])
        assert task["status"] == "succeeded"
        artifact_id = task["artifacts"]["result"]
        assert tool_client.get(f"/api/tools/artifacts/{artifact_id}").content == expected


def test_timeout_can_be_retried_and_unauthorized_call_is_denied(tool_client, settings, tmp_path):
    source = package(tmp_path, "import time\ntime.sleep(60)\n", tool_id="test.slow", timeout_seconds=1)
    ToolRegistry(settings.tools_dir).install(source, True, ("owner_api",))
    assert tool_client.get("/api/tools", headers={"Authorization": ""}).status_code == 403
    submitted = tool_client.post("/api/tools/run/test.slow", json={})
    failed = wait_for_task(tool_client, submitted.json()["id"])
    assert failed["attempts"] == 1
    assert "timed out" in failed["error"]
    retried = tool_client.post(f"/api/tools/tasks/{failed['id']}/retry")
    assert retried.status_code == 202
    assert retried.json()["error"] is None
    assert wait_for_task(tool_client, failed["id"])["attempts"] == 2


def test_worker_recovers_an_interrupted_tool_task(settings):
    from twin.main import create_app

    settings.tools_token = "test-tools-token"
    app = create_app(settings)
    service = app.state.tools
    service.registry.install(EXAMPLE, True, ("workflow",))
    with service.session_factory() as session:
        task = service.submit(session, "text.stats", {"text": "test"}, {}, caller="workflow")
        task.status = "running"
        task.attempts = 1
        session.commit()

    with TestClient(app, headers=AUTH) as client:
        result = wait_for_task(client, task.id)
    assert result["status"] == "succeeded"
    assert result["attempts"] == 2


def test_registry_reports_missing_dependencies_and_rejects_unsafe_schema(tmp_path, settings):
    registry = ToolRegistry(settings.tools_dir)
    unavailable = package(tmp_path, "", tool_id="test.missing", executables=["twin-missing-test-fixture"])
    tool = registry.install(unavailable, True, ("owner_api",))
    assert tool.public()["status"] == "unavailable"
    invalid = package(tmp_path, "", tool_id="test.invalid", input_schema={
        "type": "object", "$ref": "https://example.com/schema.json",
    })
    with pytest.raises(ToolError, match="references must stay within"):
        registry.install(invalid, True, ("owner_api",))


def test_artifacts_cannot_escape_the_output_directory(tool_client, settings, tmp_path):
    source = package(tmp_path, """
import json
import sys

json.load(sys.stdin)
print(json.dumps({'output': {}, 'artifacts': {'result': '../request.json'}}))
""", tool_id="test.outside")
    ToolRegistry(settings.tools_dir).install(source, True, ("owner_api",))
    submitted = tool_client.post("/api/tools/run/test.outside", json={})
    failed = wait_for_task(tool_client, submitted.json()["id"])
    assert failed["status"] == "failed"
    assert "inside output_dir" in failed["error"]
    assert "artifacts" not in failed
