import json
import time

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from twin.feishu.client import FeishuClient
from twin.feishu.inbox import direct_sender, receive_message
from twin.models import Task
from twin.task_types import (
    CHAT_RESET_TASK,
    CHAT_TASK,
    IMAGE_TASK,
    LINK_TASK,
    PUBLISH_TASK,
    RECORDING_TASK,
    TAG_TASK,
    TEXT_TASK,
)

OWNER_AUTH = {"Authorization": "Bearer test-tools-token"}


def payload(message_id="om_recording", owner="ou_owner", chat_type="p2p"):
    return {
        "schema": "2.0",
        "header": {"event_type": "im.message.receive_v1", "app_id": "cli_test"},
        "event": {
            "sender": {"sender_type": "user", "sender_id": {"open_id": owner}},
            "message": {"message_id": message_id, "chat_type": chat_type, "message_type": "file",
                        "content": json.dumps({"file_key": "file_test", "file_name": "语音备忘录.m4a"})},
        },
    }


def text_event(message_id, text):
    return {
        "schema": "2.0",
        "header": {"event_type": "im.message.receive_v1", "app_id": "cli_test"},
        "event": {
            "sender": {"sender_type": "user", "sender_id": {"open_id": "ou_owner"}},
            "message": {"message_id": message_id, "chat_type": "p2p", "message_type": "text",
                        "content": json.dumps({"text": text}, ensure_ascii=False)},
        },
    }


def image_event(message_id):
    return {
        "schema": "2.0",
        "header": {"event_type": "im.message.receive_v1", "app_id": "cli_test"},
        "event": {
            "sender": {"sender_type": "user", "sender_id": {"open_id": "ou_owner"}},
            "message": {"message_id": message_id, "chat_type": "p2p", "message_type": "image",
                        "content": json.dumps({"image_key": "img_test"})},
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
        self.downloads_kinds = []

    async def respond(self, request):
        if request.url.path == "/oauth/v3/token":
            self.tokens += 1
            assert request.headers["authorization"].startswith("Basic ")
            assert b"grant_type=client_credentials" in await request.aread()
            return httpx.Response(200, json={"code": 0, "access_token": "feishu-token", "expires_in": 7200})
        assert request.headers["authorization"] == "Bearer feishu-token"
        if "/resources/" in request.url.path:
            kind = request.url.params["type"]
            key = request.url.path.rsplit("/", 1)[-1]
            self.downloads += 1
            self.downloads_kinds.append(kind)
            if kind == "image":
                assert key == "img_test"
                return httpx.Response(200, headers={"Content-Type": "image/png"}, content=b"fake-png")
            assert kind == "file" and key == "file_test"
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
    settings.tools_token = "test-tools-token"
    provider = Provider()
    http = httpx.AsyncClient(transport=httpx.MockTransport(provider.respond))
    monkeypatch.setattr(main, "FeishuClient",
                        lambda app_id, secret, **kwargs: FeishuClient(app_id, secret, http, **kwargs))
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


def deliver(app, event: dict) -> None:
    from twin.feishu.inbox import receive_message

    with app.state.sessions() as session:
        receive_message(session, event, "ou_owner", "cli_test")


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
        deliver(app, payload(owner="ou_other"))
        deliver(app, payload(chat_type="group"))
        assert not recorded_tasks(client)
        for _ in range(2):
            deliver(app, payload())
        [task] = recorded_tasks(client)
        assert client.get(f"/feishu/recordings/{task['id']}", headers={"Authorization": ""}).status_code == 403
        result = wait_for_status(client, task["id"], "succeeded")
        assert [result] == client.get("/feishu/recordings").json()
        assert "下载逐字稿" in client.get("/feishu/tasks").text
        assert client.get("/feishu/inbox", follow_redirects=False).status_code == 307
        artifact_id = result["artifacts"]["transcript"]
        assert client.get(f"/api/artifacts/{artifact_id}").content.strip() == b"50 MiB accepted"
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
        deliver(app, payload())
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


def wait_task(app, task_id, status):
    deadline = time.monotonic() + 10
    last = {}
    while time.monotonic() < deadline:
        with app.state.recordings.sessions() as session:
            task = session.get(Task, task_id)
            if task is not None:
                last = {"status": task.status, "stage": task.stage, "error": task.error,
                        "output": json.loads(task.output_json or "{}")}
        if last.get("status") == status:
            return last
        time.sleep(0.04)
    pytest.fail(f"task did not reach {status}: {last}")


def newest_task(client, kind):
    rows = [task for task in client.get("/api/tasks?limit=200").json() if task["type"] == kind]
    assert rows, f"没有 {kind} 任务"
    return max(rows, key=lambda task: task["created_at"])


def wait_content(client, match):
    deadline = time.monotonic() + 8
    while time.monotonic() < deadline:
        rows = client.get("/api/content?include_creation=true").json()
        found = next((row for row in rows if match(row)), None)
        if found is not None:
            return found
        time.sleep(0.05)
    pytest.fail("内容没有入库")


def texts(provider):
    found = []
    for _, reply in provider.replies:
        if reply.get("msg_type") != "text":
            continue
        try:
            found.append(json.loads(reply["content"])["text"])
        except (KeyError, ValueError):
            continue
    return found


def test_link_flow_transcribes_and_replies_with_file(integration):
    app, provider = integration
    with TestClient(app, headers=OWNER_AUTH) as client:
        deliver(app, text_event(
            "om_link", "看看这个 https://example.com/video"))
        task = newest_task(client, LINK_TASK)
        done = wait_task(app, task["id"], "succeeded")
        assert done["stage"] == "done"
        content = wait_content(client, lambda row: row["source_type"] == "link")
        assert content["source_url"] == "https://example.com/video"
        assert content["title"] == "看看这个"
        assert content["preview"] == "50 MiB accepted"
    assert [reply["msg_type"] for _, reply in provider.replies] == ["text", "file"]
    assert provider.uploads == 1 and provider.downloads == 0
    [call] = app.state.ingest.mcp.calls
    assert call[2]["kind"] == "url" and call[2]["input"] == "https://example.com/video"


def test_image_flow_downloads_ocrs_and_replies(integration):
    app, provider = integration
    with TestClient(app, headers=OWNER_AUTH) as client:
        deliver(app, image_event("om_image"))
        task = newest_task(client, IMAGE_TASK)
        assert wait_task(app, task["id"], "succeeded")["stage"] == "done"
        content = wait_content(client, lambda row: row["source_type"] == "image")
        assert "50 MiB accepted" in content["preview"]
        assert content["title"].startswith("图片文字 · ")
    assert provider.downloads_kinds == ["image"]
    assert "已收到图片" in texts(provider)[0]
    assert "50 MiB accepted" in texts(provider)[-1]
    [call] = app.state.ingest.mcp.calls
    assert call[2]["kind"] == "image"


def test_text_command_stores_content_and_marks_draft(integration):
    app, provider = integration
    with TestClient(app, headers=OWNER_AUTH) as client:
        deliver(app, text_event(
            "om_text", "/草稿 今天想到一个观点：品牌是信任的容器"))
        task = newest_task(client, TEXT_TASK)
        assert wait_task(app, task["id"], "succeeded")["stage"] == "done"
        content = wait_content(client, lambda row: "品牌是信任的容器" in row["title"] + row["preview"])
        draft = client.get("/api/collections/draft").json()
        assert any(item["id"] == content["id"] for item in draft["items"])
    joined = "\n".join(texts(provider))
    assert "已存成内容" in joined and "草稿灵感" in joined


def test_tag_command_marks_latest_and_handles_busy_and_disabled(integration):
    app, provider = integration
    with TestClient(app, headers=OWNER_AUTH) as client:
        item = app.state.content.add_text("一条等待打标的内容", title="待打标")
        deliver(app, text_event("om_tag1", "/原创"))
        assert wait_task(app, newest_task(client, TAG_TASK)["id"], "succeeded")["stage"] == "done"
        creation = client.get("/api/collections/creation").json()
        assert any(entry["id"] == item["id"] for entry in creation["items"])
        assert "已标成「我的创作」" in texts(provider)[-1]

        with app.state.recordings.sessions() as session:
            session.add(Task(id="b" * 32, type=LINK_TASK, status="running",
                             stage="transcribe_link", title="占位转写"))
            session.commit()
        deliver(app, text_event("om_tag2", "/原创"))
        assert wait_task(app, newest_task(client, TAG_TASK)["id"], "succeeded")["stage"] == "done"
        assert "还有内容在转写" in texts(provider)[-1]

        original = app.state.recordings.collections
        app.state.recordings.collections = None
        try:
            deliver(app, text_event("om_tag3", "/原创"))
            assert wait_task(app, newest_task(client, TAG_TASK)["id"], "succeeded")["stage"] == "done"
            assert "打标功能没有启用" in texts(provider)[-1]
        finally:
            app.state.recordings.collections = original


def test_publish_command_reports_missing_draft_and_success(integration, monkeypatch):
    app, provider = integration
    with TestClient(app, headers=OWNER_AUTH) as client:
        deliver(app, text_event("om_doc1", "/文档"))
        task = newest_task(client, PUBLISH_TASK)
        assert wait_task(app, task["id"], "succeeded")["stage"] == "done"
        assert "还没有拆解完成的草稿" in texts(provider)[-1]

        async def fake_publish():
            return {"title": "草稿标题", "url": "https://doc.example/x"}

        monkeypatch.setattr(app.state.publish, "publish_latest", fake_publish)
        deliver(app, text_event("om_doc2", "/导出"))
        task = newest_task(client, PUBLISH_TASK)
        assert wait_task(app, task["id"], "succeeded")["stage"] == "done"
        assert "已发布：草稿标题" in texts(provider)[-1]


class FakeGateway:
    def __init__(self, content):
        self.content = content
        self.calls = []

    async def chat(self, model, messages, **kwargs):
        self.calls.append(messages)
        return {"choices": [{"message": {"content": self.content}}]}


def test_chat_splits_long_replies_and_keeps_history(integration):
    app, provider = integration
    long_reply = "这是一段很长的回答。\n" * 500
    fake = FakeGateway(long_reply)
    app.state.recordings.gateway = fake
    with TestClient(app, headers=OWNER_AUTH) as client:
        deliver(app, text_event("om_chat1", "帮我起个标题"))
        task = newest_task(client, CHAT_TASK)
        done = wait_task(app, task["id"], "succeeded")
        assert done["output"]["reply"] == long_reply.strip()
        assert len(texts(provider)) >= 2
        assert all(len(text) <= app.state.recordings.MAX_REPLY_CHARS for text in texts(provider))

        deliver(app, text_event("om_chat2", "再想一个"))
        task = newest_task(client, CHAT_TASK)
        assert wait_task(app, task["id"], "succeeded")["stage"] == "done"
        history = fake.calls[-1]
        assert {"role": "user", "content": "帮我起个标题"} in history
        assert {"role": "assistant", "content": long_reply.strip()} in history


def test_help_and_reset_commands_reply(integration):
    app, provider = integration
    with TestClient(app, headers=OWNER_AUTH) as client:
        deliver(app, text_event("om_help", "/帮助"))
        task = newest_task(client, CHAT_TASK)
        assert wait_task(app, task["id"], "succeeded")["stage"] == "done"
        assert texts(provider)[-1] == app.state.recordings.HELP_TEXT

        deliver(app, text_event("om_reset", "/新对话"))
        task = newest_task(client, CHAT_RESET_TASK)
        assert wait_task(app, task["id"], "succeeded")["stage"] == "done"
        assert "上下文已清空" in texts(provider)[-1]


def test_chat_failure_is_reported_back(integration):
    app, provider = integration

    class BrokenGateway:
        async def chat(self, model, messages, **kwargs):
            return {"unexpected": True}

    app.state.recordings.gateway = BrokenGateway()
    with TestClient(app, headers=OWNER_AUTH) as client:
        deliver(app, text_event("om_bad", "你好"))
        task = newest_task(client, CHAT_TASK)
        failed = wait_task(app, task["id"], "failed")
        assert "模型返回格式异常" in (failed["error"] or "")
    assert "处理失败" in texts(provider)[-1]


def test_mcp_failure_is_reported_back(integration):
    app, provider = integration

    class FailingMcp:
        async def call_named(self, name, tool, arguments, timeout=300):
            return {"ok": False, "result": "转写服务拒绝了这个链接"}

    app.state.ingest.mcp = FailingMcp()
    with TestClient(app, headers=OWNER_AUTH) as client:
        deliver(app, text_event(
            "om_fail", "看 https://example.com/video"))
        task = newest_task(client, LINK_TASK)
        failed = wait_task(app, task["id"], "failed")
        assert "MCP 转写失败" in (failed["error"] or "")
    assert "处理失败" in texts(provider)[-1] and "转写服务拒绝了这个链接" in texts(provider)[-1]


def test_link_with_draft_tag_marks_it_after_transcription(integration):
    app, provider = integration
    with TestClient(app, headers=OWNER_AUTH) as client:
        deliver(app, text_event(
            "om_link_draft", "看这个 https://example.com/video /草稿"))
        task = newest_task(client, LINK_TASK)
        assert wait_task(app, task["id"], "succeeded")["stage"] == "done"
        content = wait_content(client, lambda row: row["source_type"] == "link")
        draft = client.get("/api/collections/draft").json()
        assert any(item["id"] == content["id"] for item in draft["items"])
    assert any("已标成「草稿灵感」" in text for text in texts(provider))


def test_text_command_can_mark_creation(integration):
    app, provider = integration
    with TestClient(app, headers=OWNER_AUTH) as client:
        deliver(app, text_event(
            "om_text_creation", "/原创 今天想到一个原创观点"))
        task = newest_task(client, TEXT_TASK)
        assert wait_task(app, task["id"], "succeeded")["stage"] == "done"
        content = wait_content(client, lambda row: "原创观点" in row["title"] + row["preview"])
        creation = client.get("/api/collections/creation").json()
        assert any(item["id"] == content["id"] for item in creation["items"])
    assert "已标成「我的创作」" in texts(provider)[-1]


def test_tag_without_content_says_so(integration):
    app, provider = integration
    with TestClient(app, headers=OWNER_AUTH) as client:
        deliver(app, text_event("om_tag_empty", "/草稿"))
        task = newest_task(client, TAG_TASK)
        assert wait_task(app, task["id"], "succeeded")["stage"] == "done"
    assert "还没有可打标的内容" in texts(provider)[-1]


def test_chat_history_excludes_turns_before_reset(integration):
    app, provider = integration
    fake = FakeGateway("简短回答")
    app.state.recordings.gateway = fake
    with TestClient(app, headers=OWNER_AUTH) as client:
        deliver(app, text_event("om_h1", "第一问"))
        assert wait_task(app, newest_task(client, CHAT_TASK)["id"], "succeeded")["stage"] == "done"
        deliver(app, text_event("om_h2", "/新对话"))
        assert wait_task(app, newest_task(client, CHAT_RESET_TASK)["id"], "succeeded")["stage"] == "done"
        deliver(app, text_event("om_h3", "第二问"))
        assert wait_task(app, newest_task(client, CHAT_TASK)["id"], "succeeded")["stage"] == "done"
    assert fake.calls[-1][-1] == {"role": "user", "content": "第二问"}
    assert all("第一问" not in message["content"] for message in fake.calls[-1])


def test_disabled_collaborators_report_clearly(integration):
    app, provider = integration
    with TestClient(app, headers=OWNER_AUTH) as client:
        app.state.recordings.publish = None
        deliver(app, text_event("om_off1", "/文档"))
        assert wait_task(app, newest_task(client, PUBLISH_TASK)["id"], "succeeded")["stage"] == "done"
        assert "发布功能没有启用" in texts(provider)[-1]

        content = app.state.recordings.content
        app.state.recordings.content = None
        try:
            deliver(app, text_event("om_off2", "/草稿 一段文字"))
            assert wait_task(app, newest_task(client, TEXT_TASK)["id"], "succeeded")["stage"] == "done"
            assert "文字入库功能没有启用" in texts(provider)[-1]
        finally:
            app.state.recordings.content = content

        ingest = app.state.recordings.ingest
        app.state.recordings.ingest = None
        try:
            deliver(app, payload("om_off3"))
            failed = wait_task(app, newest_task(client, RECORDING_TASK)["id"], "failed")
            assert "内容入库服务未启用" in (failed["error"] or "")
        finally:
            app.state.recordings.ingest = ingest

        gateway = app.state.recordings.gateway
        app.state.recordings.gateway = None
        try:
            deliver(app, text_event("om_off4", "你好"))
            failed = wait_task(app, newest_task(client, CHAT_TASK)["id"], "failed")
            assert "对话功能未启用" in (failed["error"] or "")
        finally:
            app.state.recordings.gateway = gateway


def test_model_failures_are_reported(integration):
    app, provider = integration
    app.state.recordings.gateway = FakeGateway("")
    with TestClient(app, headers=OWNER_AUTH) as client:
        deliver(app, text_event("om_empty", "你好"))
        failed = wait_task(app, newest_task(client, CHAT_TASK)["id"], "failed")
        assert "模型没有返回内容" in (failed["error"] or "")

        class ExplodingGateway:
            async def chat(self, model, messages, **kwargs):
                raise ValueError("boom")

        app.state.recordings.gateway = ExplodingGateway()
        deliver(app, text_event("om_boom", "再来"))
        failed = wait_task(app, newest_task(client, CHAT_TASK)["id"], "failed")
        assert "内部错误" in (failed["error"] or "")
    assert any("处理失败" in text for text in texts(provider))
