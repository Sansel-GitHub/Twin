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

    class FakeMcp:
        def __init__(self):
            self.calls = []

        async def call_named(self, name, tool, arguments, timeout=300):
            self.calls.append((name, tool, arguments))
            return {"ok": True, "result": {
                "state": "done", "text": "50 MiB accepted", "language": "zh",
                "duration_sec": 2.0, "segment_count": 1,
            }}

    fake_mcp = FakeMcp()
    app.state.ingest.mcp = fake_mcp
    app.state.ingest.server = "infomcp"
    app.state.recordings.mcp = fake_mcp
    app.state.recordings.mcp_server = "infomcp"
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
        assert "下载逐字稿" in client.get("/feishu/tasks").text
        assert client.get("/feishu/inbox", follow_redirects=False).status_code == 307
        artifact_id = result["artifacts"]["transcript"]
        assert client.get(f"/api/tools/artifacts/{artifact_id}").content.strip() == b"50 MiB accepted"
        assert result["source_artifact_id"] == task["id"]

        deadline = time.monotonic() + 8
        content = None
        while time.monotonic() < deadline:
            rows = client.get("/api/content").json()
            content = next((row for row in rows if row["id"] == result["tool_task_id"]), None)
            if content is not None:
                break
            time.sleep(0.05)
        assert content is not None
        assert content["text_artifact_id"] == artifact_id
        assert content["source_type"] == "recording"
        assert content["preview"] == "50 MiB accepted"
    assert (provider.downloads, provider.uploads, provider.tokens) == (1, 1, 1)
    assert [reply["msg_type"] for _, reply in provider.replies] == ["text", "file"]
    assert all(path.endswith("/om_recording/reply") for path, _ in provider.replies)
    [call] = app.state.ingest.mcp.calls
    assert call[0] == "infomcp" and call[1] == "process"
    assert call[2]["kind"] == "audio" and call[2]["input"].endswith("recording.m4a")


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


def test_mcp_text_formats_timestamped_segments(tmp_path):
    from twin.ingest import ContentIngestService

    transcript = tmp_path / "transcript.txt"
    transcript.write_text("你好\n", encoding="utf-8")
    (tmp_path / "segments.json").write_text(
        json.dumps([{"start": 0.1, "end": 1.0, "text": "你好"},
                    {"start": 1.0, "end": 2.0, "text": "世界"}], ensure_ascii=False),
        encoding="utf-8")
    plain, text = ContentIngestService._text({
        "state": "done", "text_path": str(transcript), "text": "你好 世界",
    })
    assert plain == "你好\n世界"
    assert "[0.1 - 1.0] 你好" in text
    assert "[1.0 - 2.0] 世界" in text
