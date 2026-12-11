import pytest

AUTH = {"Authorization": "Bearer test-tools-token"}


@pytest.fixture
def chat_client(client, settings):
    settings.tools_token = "test-tools-token"
    client.headers.update(AUTH)
    return client


@pytest.mark.asyncio
async def test_chat_conversation_crud_and_sse_stream(chat_client):
    client = chat_client
    app = client.app

    async def fake_stream(messages, model):
        assert messages[0]["role"] == "system"
        assert any(message["content"] == "你好，介绍一下 Twin" for message in messages)
        yield "你好"
        yield "，世界"

    app.state.chat.stream = fake_stream
    created = client.post("/api/chat/conversations", json={})
    assert created.status_code == 201
    conversation = created.json()
    assert conversation["title"] == "新对话"

    response = client.post(f"/api/chat/conversations/{conversation['id']}/messages",
                           json={"content": "你好，介绍一下 Twin"})
    assert response.status_code == 200
    assert "event: meta" in response.text
    assert "event: delta" in response.text
    assert "event: done" in response.text
    assert "你好，世界" in response.text

    detail = client.get(f"/api/chat/conversations/{conversation['id']}").json()
    assert detail["title"].startswith("你好，介绍一下 Twin")
    assert [message["role"] for message in detail["messages"]] == ["user", "assistant"]
    assert detail["messages"][1]["content"] == "你好，世界"

    listed = client.get("/api/chat/conversations").json()
    assert listed[0]["id"] == conversation["id"]
    assert listed[0]["has_messages"] is True
    assert "你好，世界" in listed[0]["last_message"]

    renamed = client.patch(f"/api/chat/conversations/{conversation['id']}",
                           json={"title": "Twin 介绍"})
    assert renamed.status_code == 200
    assert renamed.json()["title"] == "Twin 介绍"

    deleted = client.delete(f"/api/chat/conversations/{conversation['id']}")
    assert deleted.status_code == 200
    assert client.get(f"/api/chat/conversations/{conversation['id']}").status_code == 404


def test_chat_page_and_models(chat_client):
    client = chat_client
    page = client.get("/chat")
    assert page.status_code == 200
    assert "AI 对话" in page.text or "和 Twin 聊聊" in page.text
    models = client.get("/api/chat/models")
    assert models.status_code == 200
    assert isinstance(models.json(), list)


def _insert_attachment(app, conversation_id, message_id="", transcript="这是附件里的文字。"):
    from twin.models import ChatAttachment

    with app.state.sessions() as session:
        row = ChatAttachment(conversation_id=conversation_id, message_id=message_id,
                             kind="image", filename="photo.png", transcript=transcript,
                             status="done")
        session.add(row)
        session.commit()
        return row.id


@pytest.mark.asyncio
async def test_chat_url_triggers_mcp_context(chat_client, monkeypatch):
    client = chat_client
    app = client.app

    async def fake_process_url(conversation_id, message_id, url):
        attachment_id = _insert_attachment(app, conversation_id, message_id,
                                           "链接转写：这是一段视频里的内容。")
        with app.state.sessions() as session:
            from twin.models import ChatAttachment
            row = session.get(ChatAttachment, attachment_id)
            return app.state.chat_media.serialize(row)

    monkeypatch.setattr(app.state.chat_media, "process_url", fake_process_url)

    async def fake_stream(messages, model):
        assert any("链接转写：这是一段视频里的内容。" in message["content"] for message in messages)
        yield "收到了"

    app.state.chat.stream = fake_stream
    conversation = client.post("/api/chat/conversations", json={}).json()
    response = client.post(f"/api/chat/conversations/{conversation['id']}/messages",
                           json={"content": "看看这个 https://example.com/video"})
    assert response.status_code == 200
    assert "event: status" in response.text
    assert "event: attachment" in response.text
    assert "收到了" in response.text


@pytest.mark.asyncio
async def test_chat_upload_and_attachment_message(chat_client, monkeypatch):
    client = chat_client
    app = client.app

    async def fake_upload(conversation_id, filename, chunks):
        attachment_id = _insert_attachment(app, conversation_id, transcript="图片里的标题：测试")
        with app.state.sessions() as session:
            from twin.models import ChatAttachment
            return app.state.chat_media.serialize(session.get(ChatAttachment, attachment_id))

    monkeypatch.setattr(app.state.chat_media, "upload", fake_upload)

    async def fake_stream(messages, model):
        assert any("图片里的标题：测试" in message["content"] for message in messages)
        yield "看到了"

    app.state.chat.stream = fake_stream
    conversation = client.post("/api/chat/conversations", json={}).json()
    uploaded = client.post(f"/api/chat/conversations/{conversation['id']}/attachments?filename=photo.png",
                           content=b"fake-image")
    assert uploaded.status_code == 200, uploaded.text
    attachment = uploaded.json()
    assert attachment["status"] == "done"

    response = client.post(f"/api/chat/conversations/{conversation['id']}/messages",
                           json={"content": "", "attachment_ids": [attachment["id"]]})
    assert response.status_code == 200, response.text
    assert "event: attachment" in response.text
    assert "看到了" in response.text

    detail = client.get(f"/api/chat/conversations/{conversation['id']}").json()
    assert detail["messages"][0]["content"] == "（附件）"
    assert detail["messages"][0]["attachments"][0]["id"] == attachment["id"]
    assert detail["messages"][1]["content"] == "看到了"


def test_chat_attachment_enters_content_management(chat_client):
    import time

    client = chat_client
    app = client.app

    class FakeMcp:
        async def call_named(self, name, tool, arguments, timeout=300):
            assert name == "infomcp" and tool == "process"
            return {"ok": True, "result": {
                "state": "done", "text": "图片里的标题：共享入库", "language": "zh",
                "duration_sec": 0, "segment_count": 0,
            }}

    app.state.ingest.mcp = FakeMcp()
    app.state.ingest.server = "infomcp"
    conversation = client.post("/api/chat/conversations", json={}).json()
    uploaded = client.post(
        f"/api/chat/conversations/{conversation['id']}/attachments?filename=note.png",
        content=b"fake-image")
    assert uploaded.status_code == 200, uploaded.text
    attachment = uploaded.json()
    assert attachment["status"] == "done", attachment
    assert attachment["content_id"]

    deadline = time.monotonic() + 8
    content = None
    while time.monotonic() < deadline:
        rows = client.get("/api/content").json()
        content = next((row for row in rows if row["id"] == attachment["content_id"]), None)
        if content is not None:
            break
        time.sleep(0.05)
    assert content is not None
    assert content["source_type"] == "image"
    assert content["preview"].startswith("图片里的标题")

    async def fake_stream(messages, model):
        assert any("图片里的标题：共享入库" in message["content"] for message in messages)
        yield "看到了"

    app.state.chat.stream = fake_stream
    sent = client.post(f"/api/chat/conversations/{conversation['id']}/messages",
                       json={"content": "图片里写了什么", "attachment_ids": [attachment["id"]]})
    assert sent.status_code == 200, sent.text
    detail = client.get(f"/api/chat/conversations/{conversation['id']}").json()
    assert detail["messages"][0]["attachments"][0]["content_id"] == attachment["content_id"]


def test_douyin_link_detection():
    from twin.ingest import douyin_link

    assert douyin_link("https://v.douyin.com/tXdCvOQAywA/")
    assert douyin_link("https://www.douyin.com/video/7716488476719839595")
    assert douyin_link("https://www.iesdouyin.com/share/video/1/")
    assert not douyin_link("https://www.bilibili.com/video/BV1xx411c7mD")
    assert not douyin_link("https://notdouyin.com/video/1")


def test_chat_link_picks_transcribe_server_by_host(chat_client, monkeypatch):
    import time

    client = chat_client
    app = client.app
    douyin = "https://v.douyin.com/tXdCvOQAywA/"
    bilibili = "https://www.bilibili.com/video/BV1xx411c7mD"
    calls = []

    class FakeMcp:
        async def call_named(self, name, tool, arguments, timeout=300):
            calls.append((name, tool, arguments))
            text = "抖音里的收藏机器人" if tool == "douyin_asr" else "B 站视频转写"
            return {"ok": True, "result": {"state": "done", "text": text, "language": "zh",
                                           "duration_sec": 78}}

    async def fake_title(url):
        return "抖音里的收藏机器人" if "douyin" in url else "B 站视频"

    async def fake_stream(messages, model):
        yield "收到了"

    app.state.ingest.mcp = FakeMcp()
    monkeypatch.setattr(app.state.chat_media, "_link_title", fake_title)
    app.state.chat.stream = fake_stream
    conversation = client.post("/api/chat/conversations", json={}).json()

    sent = client.post(f"/api/chat/conversations/{conversation['id']}/messages",
                       json={"content": f"帮我看看 {douyin}"})
    assert sent.status_code == 200, sent.text
    assert calls[-1] == ("douyin", "douyin_asr", {"share": douyin})

    detail = client.get(f"/api/chat/conversations/{conversation['id']}").json()
    attachment = detail["messages"][0]["attachments"][0]
    assert attachment["status"] == "done", attachment
    assert attachment["content_id"]

    deadline = time.monotonic() + 8
    content = None
    while time.monotonic() < deadline:
        rows = client.get("/api/content").json()
        content = next((row for row in rows if row["id"] == attachment["content_id"]), None)
        if content is not None:
            break
        time.sleep(0.05)
    assert content is not None
    assert content["source_type"] == "link"
    assert content["detail"].startswith("v.douyin.com")

    sent = client.post(f"/api/chat/conversations/{conversation['id']}/messages",
                       json={"content": f"再看看 {bilibili}"})
    assert sent.status_code == 200, sent.text
    assert calls[-1][0] == "infomcp" and calls[-1][1] == "process"
    assert calls[-1][2]["input"] == bilibili


def test_chat_x_link_uses_xinfo_and_keeps_article_images(chat_client, monkeypatch):
    import time

    client = chat_client
    app = client.app
    url = "https://x.com/yangleiocx3/status/2129571386637136371"
    calls = []

    class FakeMcp:
        async def call_named(self, name, tool, arguments, timeout=300):
            calls.append((name, tool, arguments))
            return {"ok": True, "result": {
                "state": "done",
                "title": "AI 做视频的所有秘诀，全在这一篇了",
                "text": ("# AI 做视频的所有秘诀，全在这一篇了\n\n[原文](%s) · @yangleiocx3\n\n"
                         "## 一、做 AI 视频，一共就 5 条路\n\n- 代码动效\n- 3D 软件\n\n"
                         "![](https://pbs.twimg.com/media/example.jpg)\n" % url),
                "images": ["https://pbs.twimg.com/media/example.jpg"],
                "char_count": 96,
            }}

    async def fake_title(page_url):
        return "x.com"

    async def fake_stream(messages, model):
        yield "收到了"

    app.state.ingest.mcp = FakeMcp()
    monkeypatch.setattr(app.state.chat_media, "_link_title", fake_title)
    app.state.chat.stream = fake_stream
    conversation = client.post("/api/chat/conversations", json={}).json()

    sent = client.post(f"/api/chat/conversations/{conversation['id']}/messages",
                       json={"content": f"这篇很好 {url}"})
    assert sent.status_code == 200, sent.text
    assert calls[-1] == ("xinfo", "x_article", {"share": url})

    detail = client.get(f"/api/chat/conversations/{conversation['id']}").json()
    attachment = detail["messages"][0]["attachments"][0]
    assert attachment["status"] == "done", attachment
    assert attachment["filename"] == "AI 做视频的所有秘诀，全在这一篇了"

    deadline = time.monotonic() + 8
    content = None
    while time.monotonic() < deadline:
        rows = client.get("/api/content").json()
        content = next((row for row in rows if row["id"] == attachment["content_id"]), None)
        if content is not None:
            break
        time.sleep(0.05)
    assert content is not None
    assert content["title"] == "AI 做视频的所有秘诀，全在这一篇了"
    assert "图文" in content["detail"] and "1 张图" in content["detail"]
    assert "![" not in content["preview"] and "#" not in content["preview"]


@pytest.mark.asyncio
async def test_x_link_title_skips_anonymous_page_fetch():
    from twin.chat_media import ChatMediaService

    started = __import__("time").monotonic()
    title = await ChatMediaService._link_title("https://x.com/yangleiocx3/status/1")
    assert title == "x.com"
    assert __import__("time").monotonic() - started < 1


def test_web_help_command_answers_without_asking_the_model(chat_client):
    app = chat_client.app
    called = []

    async def fake_stream(messages, model):
        called.append(model)
        yield "不该出现"

    app.state.chat.stream = fake_stream
    conversation = chat_client.post("/api/chat/conversations", json={}).json()
    response = chat_client.post(f"/api/chat/conversations/{conversation['id']}/messages",
                                json={"content": "/帮助"})
    assert response.status_code == 200
    assert "网页端能做的" in response.text
    assert called == []
    detail = chat_client.get(f"/api/chat/conversations/{conversation['id']}").json()
    assert detail["messages"][-1]["role"] == "assistant"
    assert detail["messages"][-1]["content"].startswith("网页端能做的")


def test_web_unknown_command_points_at_help_instead_of_the_model(chat_client):
    app = chat_client.app

    async def fake_stream(messages, model):
        raise AssertionError("命令不该发给模型")
        yield ""

    app.state.chat.stream = fake_stream
    conversation = chat_client.post("/api/chat/conversations", json={}).json()
    response = chat_client.post(f"/api/chat/conversations/{conversation['id']}/messages",
                                json={"content": "/草稿"})
    assert response.status_code == 200
    assert "网页端没有这个命令" in response.text
    assert "/帮助" in response.text


def test_web_new_conversation_command_explains_the_button(chat_client):
    app = chat_client.app

    async def fake_stream(messages, model):
        raise AssertionError("命令不该发给模型")
        yield ""

    app.state.chat.stream = fake_stream
    conversation = chat_client.post("/api/chat/conversations", json={}).json()
    response = chat_client.post(f"/api/chat/conversations/{conversation['id']}/messages",
                                json={"content": "/新对话"})
    assert response.status_code == 200
    assert "新对话" in response.text
