import json

import pytest
from fastapi.testclient import TestClient

from twin.feishu.inbox import LINK_TASK, PUBLISH_TASK, RECORDING_TASK, TAG_TASK, TEXT_TASK, build_task, split_tags
from twin.models import ContentRecord, Task

AUTH = {"Authorization": "Bearer test-tools-token"}


def test_split_tags_extracts_markers_and_strips_them():
    assert split_tags("看这个 https://example.com/v /草稿") == ("看这个 https://example.com/v", ["draft"])
    assert split_tags("/原创") == ("", ["creation"])
    assert split_tags("#草稿 这段") == ("这段", ["draft"])
    assert split_tags("普通一句话") == ("普通一句话", [])


def test_url_message_carries_requested_tags():
    task = build_task(None, "a" * 32, "m1", "text", {"text": "https://example.com/v /草稿"})
    assert task.type == LINK_TASK
    payload = json.loads(task.input_json)
    assert payload["tags"] == ["draft"]
    assert payload["url"] == "https://example.com/v"
    assert "/草稿" not in payload["text"]


def test_bare_marker_targets_the_latest_content():
    task = build_task(None, "b" * 32, "m2", "text", {"text": "/原创"})
    assert task.type == TAG_TASK
    assert json.loads(task.input_json)["keys"] == ["creation"]


def test_plain_text_still_goes_to_the_model():
    task = build_task(None, "c" * 32, "m3", "text", {"text": "帮我理一下这个想法"})
    assert task.type == "feishu.chat"


@pytest.fixture()
def tagged_app(settings, tmp_path):
    from twin.main import create_app

    settings.tools_token = "test-tools-token"
    app = create_app(settings)
    artifact_id = app.state.tools.artifacts.write_text(
        "d" * 32, 1, "transcript", "一段用来打标的测试内容。")
    path = app.state.tools.artifacts.path(artifact_id)
    with app.state.tools.session_factory() as session:
        session.add(ContentRecord(
            id="d" * 32, source_type="link", title="测试视频", detail="example.com",
            source_url="https://example.com", text_artifact_id=artifact_id,
            text_path=str(path), preview="一段用来打标的测试内容。", char_count=12,
        ))
        session.commit()
    return app


def test_tag_command_marks_the_latest_content(tagged_app):
    app = tagged_app
    with TestClient(app, headers=AUTH):
        item = app.state.collections.tag_latest("draft")
        assert item["id"] == "d" * 32
        assert item["collections"] == ["draft"]
        drafts = app.state.drafts.for_contents()
        assert drafts["d" * 32]["status"] in {"pending", "running"}


def test_other_collection_does_not_start_a_draft_analysis(tagged_app):
    app = tagged_app
    with TestClient(app, headers=AUTH):
        item = app.state.collections.tag_latest("creation")
        assert item["collections"] == ["creation"]
        assert app.state.drafts.for_contents() == {}


@pytest.mark.asyncio
async def test_workflow_applies_tags_once_the_content_exists(tagged_app):
    app = tagged_app
    with TestClient(app, headers=AUTH):
        workflow = app.state.recordings
        assert workflow.collections is not None
        note = await workflow._apply_tags(object(), {"tags": ["draft"]}, {"tool_task_id": "d" * 32})
        assert "草稿灵感" in note
        assert app.state.content.get_item("d" * 32)["collections"] == ["draft"]


def test_tag_command_waits_while_a_transcription_is_running(tagged_app):
    app = tagged_app
    with TestClient(app, headers=AUTH):
        with app.state.tools.session_factory() as session:
            session.add(Task(id="f" * 32, type=RECORDING_TASK, status="running",
                             stage="transcribe", title="转写中的录音", attempts=1))
            session.commit()
        busy, just_finished = app.state.recordings._ingest_state()
        assert busy is True
        assert just_finished is False


def test_text_draft_becomes_a_content_record():
    task = build_task(None, "9" * 32, "m9", "text", {"text": "/草稿 一句还没成稿的想法"})
    assert task.type == TEXT_TASK
    payload = json.loads(task.input_json)
    assert payload["tags"] == ["draft"]
    assert payload["text"] == "一句还没成稿的想法"


class RecordingClient:
    def __init__(self):
        self.replies = []

    async def reply(self, message_id, uuid_value, kind, body):
        self.replies.append(body.get("text", ""))

    async def close(self):
        return None


@pytest.mark.asyncio
async def test_text_draft_is_stored_tagged_and_queued(tagged_app):
    app = tagged_app
    with TestClient(app, headers=AUTH):
        workflow = app.state.recordings
        stub = RecordingClient()
        workflow.client = stub
        task = Task(id="9" * 32, type=TEXT_TASK, status="running", stage="store", title="飞书文字入库",
                    attempts=1, input_json=json.dumps(
                        {"message_id": "m9", "text": " 一句还没成稿的想法 ", "tags": ["draft"]},
                        ensure_ascii=False))
        with app.state.tools.session_factory() as session:
            session.add(task)
            session.commit()
        await workflow._store_text(task, json.loads(task.input_json))

        assert stub.replies and "已存成内容" in stub.replies[0]
        rows = app.state.content.items(include_creation=True)
        stored = [row for row in rows if row["source_type"] == "text"]
        assert len(stored) == 1
        item = stored[0]
        assert item["collections"] == ["draft"]
        assert item["analysis"]["status"] in {"pending", "running"}
        assert app.state.drafts.for_contents()[item["id"]]["status"] in {"pending", "running"}


def test_publish_command_is_routed():
    task = build_task(None, "8" * 32, "m8", "text", {"text": "/文档"})
    assert task.type == PUBLISH_TASK
    assert json.loads(task.input_json)["message_id"] == "m8"
