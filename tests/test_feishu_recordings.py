import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from twin.feishu.client import FeishuClient
from twin.feishu.inbox import RECORDING_TASK, direct_sender, receive_message
from twin.models import Task

OWNER_AUTH = {"Authorization": "Bearer test-tools-token"}


def payload(message_id="om_recording", owner="ou_owner", chat_type="p2p"):
    return {
        "schema": "2.0",
        "header": {"event_type": "im.message.receive_v1", "app_id": "cli_test", "token": "callback-token"},
        "event": {
            "sender": {"sender_type": "user", "sender_id": {"open_id": owner}},
            "message": {"message_id": message_id, "chat_type": chat_type, "message_type": "file",
                        "content": json.dumps({"file_key": "file_test", "file_name": "语音备忘录.m4a"})},
        },
    }


class FakeAudio(httpx.AsyncByteStream):
    async def __aiter__(self):
        chunk = b"x" * (1024 * 1024)
        for _ in range(50):
            yield chunk


class Provider:
    def __init__(self):
        self.downloads = 0
        self.uploads = 0
        self.replies = []
        self.tokens = 0
        self.fail_file_once = False

    async def respond(self, request):
        if request.url.path == "/oauth/v3/token":
            self.tokens += 1
            assert request.headers["authorization"].startswith("Basic ")
            assert b"grant_type=client_credentials" in await request.aread()
            return httpx.Response(200, json={"code": 0, "access_token": "feishu-token", "expires_in": 7200})
        assert request.headers["authorization"] == "Bearer feishu-token"
        if "/resources/" in request.url.path:
            assert request.url.params["type"] == "file"
            assert request.url.path.endswith("/resources/file_test")
            self.downloads += 1
            return httpx.Response(200, headers={"Content-Type": "audio/mp4"}, stream=FakeAudio())
        if request.url.path == "/open-apis/im/v1/files":
            self.uploads += 1
            body = await request.aread()
            assert b"transcript.txt" in body and b"50 MiB accepted" in body
            return httpx.Response(200, json={"code": 0, "data": {"file_key": "file_transcript"}})
        assert request.url.path.endswith("/reply")
        reply = json.loads(await request.aread())
        self.replies.append((request.url.path, reply))
        if reply["msg_type"] == "file" and self.fail_file_once:
            self.fail_file_once = False
            return httpx.Response(429, json={"code": 99991400})
        return httpx.Response(200, json={"code": 0})


@pytest.fixture
def integration(settings, tmp_path, monkeypatch):
    from twin import main

    settings.feishu_app_id = "cli_test"
    settings.feishu_app_secret = "test-secret"
    settings.feishu_owner_open_id = "ou_owner"
    settings.feishu_verification_token = "callback-token"
    settings.tools_token = "test-tools-token"
    provider = Provider()
    http = httpx.AsyncClient(transport=httpx.MockTransport(provider.respond))
    monkeypatch.setattr(main, "FeishuClient", lambda app_id, secret: FeishuClient(app_id, secret, http))
    app = main.create_app(settings)
    pack = tmp_path / "asr-stub"
    pack.mkdir()
    (pack / "tool.json").write_text(json.dumps({
        "schema_version": 1, "id": "audio.transcribe", "version": "1.0.0",
        "name": "Test transcriber", "description": "Records file size and writes a transcript fixture.",
        "entrypoint": "run.py", "file_inputs": ["media"],
        "input_schema": {"type": "object", "properties": {"timestamps": {"type": "boolean"}},
                         "required": ["timestamps"], "additionalProperties": False},
        "output_schema": {"type": "object"},
    }))
    (pack / "run.py").write_text("""
import json
import sys
from pathlib import Path

request = json.load(sys.stdin)
assert request['input']['timestamps'] is True
assert Path(request['files']['media']).stat().st_size == 50 * 1024 * 1024
(Path(request['output_dir']) / 'transcript.txt').write_text('[00:00:00.000] 50 MiB accepted')
print(json.dumps({'output': {}, 'artifacts': {'transcript': 'transcript.txt'}}))
""")
    app.state.tools.registry.install(pack, True, ("workflow",))
    return app, provider


def recorded_tasks(client):
    return [task for task in client.get("/api/tasks").json() if task["type"] == RECORDING_TASK]


def wait_for_status(client, task_id, status):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        response = client.get(f"/feishu/recordings/{task_id}")
        assert response.status_code == 200
        task = response.json()
        if task["status"] == status:
            return task
        time.sleep(0.04)
    pytest.fail(f"recording did not reach {status}: {task}")


def test_direct_feishu_recording_streams_dedupes_and_replies(integration):
    app, provider = integration
    with TestClient(app, headers=OWNER_AUTH) as client:
        assert client.post("/feishu/events", json=payload(owner="ou_other")).status_code == 200
        assert client.post("/feishu/events", json=payload(chat_type="group")).status_code == 200
        assert not recorded_tasks(client)
        for _ in range(2):
            assert client.post("/feishu/events", json=payload()).status_code == 200
        [task] = recorded_tasks(client)
        assert client.get(f"/feishu/recordings/{task['id']}", headers={"Authorization": ""}).status_code == 403
        result = wait_for_status(client, task["id"], "succeeded")
        assert [result] == client.get("/feishu/recordings").json()
        assert "下载逐字稿" in client.get("/feishu/inbox").text
        artifact_id = result["artifacts"]["transcript"]
        assert client.get(f"/api/tools/artifacts/{artifact_id}").content.endswith(b"50 MiB accepted")
        assert result["source_artifact_id"] == task["id"]
    assert (provider.downloads, provider.uploads, provider.tokens) == (1, 1, 1)
    assert [reply["msg_type"] for _, reply in provider.replies] == ["text", "file"]
    assert all(path.endswith("/om_recording/reply") for path, _ in provider.replies)


def test_retry_resumes_reply_without_downloading_or_transcribing_again(integration):
    app, provider = integration
    provider.fail_file_once = True
    with TestClient(app, headers=OWNER_AUTH) as client:
        client.post("/feishu/events", json=payload())
        [task] = recorded_tasks(client)
        failed = wait_for_status(client, task["id"], "failed")
        assert failed["stage"] == "reply"
        assert client.post(f"/feishu/recordings/{task['id']}/retry").status_code == 202
        done = wait_for_status(client, task["id"], "succeeded")
        assert done["tool_task_id"] == failed["tool_task_id"]
        assert done["attempts"] == 2
    assert (provider.downloads, provider.uploads) == (1, 1)
    file_replies = [reply for _, reply in provider.replies if reply["msg_type"] == "file"]
    assert len(file_replies) == 2 and file_replies[0]["uuid"] == file_replies[1]["uuid"]


def test_restart_recovers_checkpointed_delivery(integration):
    app, provider = integration
    with app.state.recordings.sessions() as session:
        receive_message(session, payload(), "ou_owner", "cli_test")
        task = session.scalar(select(Task).where(Task.type == RECORDING_TASK))
        task.status = "running"
        task.stage = "reply"
        task.attempts = 1
        task.output_json = json.dumps({"reply_file_key": "file_transcript"})
        session.commit()
        task_id = task.id
    with TestClient(app, headers=OWNER_AUTH) as client:
        assert wait_for_status(client, task_id, "succeeded")["attempts"] == 2
    assert (provider.downloads, provider.uploads) == (0, 0)
    assert [reply["msg_type"] for _, reply in provider.replies] == ["file"]


def test_vendor_sdk_round_trip_preserves_message_fields():
    import lark_oapi as lark
    from lark_oapi.api.im.v1 import P2ImMessageReceiveV1

    event = lark.JSON.unmarshal(json.dumps(payload()), P2ImMessageReceiveV1)
    parsed = json.loads(lark.JSON.marshal(event))
    assert direct_sender(parsed) == "ou_owner"
    assert parsed["header"]["app_id"] == "cli_test"
    assert json.loads(parsed["event"]["message"]["content"])["file_key"] == "file_test"
