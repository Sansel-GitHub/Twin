import json

import pytest
from fastapi.testclient import TestClient

from twin.feishu.publish import FeishuDocsPublisher, blocks_for_document, build_publisher, to_blocks
from twin.models import ContentDraft, ContentRecord
from twin.publish import (
    AutoPublisher,
    DraftDocument,
    LocalPublisher,
    PublishedDoc,
    PublishError,
    PublishService,
    PublishUnavailable,
    render_draft,
)

AUTH = {"Authorization": "Bearer test-tools-token"}

ITEM = {
    "id": "a" * 32,
    "title": "投一万广告只卖一万",
    "source_url": "https://example.com/v",
    "source_type": "link",
}

DRAFT = {
    "status": "succeeded",
    "skill": "draft.spark",
    "skill_version": "1.0.1",
    "result": {
        "summary": "真正值钱的是那笔广告账。",
        "sparks": [{
            "point": "广告买不来信任",
            "evidence": "我投一万广告只卖一万",
            "why_worth": "具体数字撑起反常识",
            "angle": "把投放账单摊开讲",
        }],
        "creation": {
            "title": "投一万广告只卖一万",
            "hook": "我投了一万块广告，收回一万。",
            "outline": [{"section": "先给账单", "purpose": "用结果抓人"}],
            "opening": "我投了一万块广告，收回一万。这不是失败，是买了个教训。",
        },
    },
}


def test_render_keeps_the_parts_that_make_it_writable():
    document = render_draft(ITEM, DRAFT)
    assert document.title == "投一万广告只卖一万"
    for fragment in ("我投了一万块广告，收回一万。", "原文证据：我投一万广告只卖一万",
                     "## 大纲", "先给账单", "## 开头正文", "draft.spark v1.0.1",
                     "https://example.com/v"):
        assert fragment in document.markdown


def test_to_blocks_maps_markdown_to_feishu_block_types():
    blocks = to_blocks("# 标题\n\n> 钩子\n\n## 小节\n\n- 一条\n\n1. 第一\n\n正文")
    kinds = [block["block_type"] for block in blocks]
    assert kinds == [3, 15, 4, 12, 13, 2]


@pytest.mark.asyncio
async def test_local_publisher_writes_the_markdown(tmp_path):
    publisher = LocalPublisher(tmp_path / "exports")
    published = await publisher.publish(DraftDocument(title="测试 草稿", markdown="# 标题\n"))
    assert published.provider == "local"
    assert published.url.endswith(".md")
    assert (tmp_path / "exports" / published.doc_id).read_text(encoding="utf-8").startswith("# 标题")


def test_build_publisher_defaults_to_local_and_honours_explicit_target(settings):
    assert build_publisher(settings, None).name == "local"

    settings.publish_target = "local"
    assert build_publisher(settings, None).name == "local"

    settings.publish_target = "nothing"
    with pytest.raises(PublishError):
        build_publisher(settings, None)


def test_feishu_publisher_reports_what_is_missing():
    publisher = FeishuDocsPublisher(None)
    status = publisher.status()
    assert status["provider"] == "feishu_docs"
    assert status["available"] is False
    assert "扫码" in status["detail"]


@pytest.fixture()
def publish_app(settings, tmp_path):
    from twin.main import create_app

    settings.tools_token = "test-tools-token"
    app = create_app(settings)
    artifact_id = app.state.artifacts.write_text("b" * 32, 1, "text", "一段草稿正文。")
    path = app.state.artifacts.path(artifact_id)
    with app.state.sessions() as session:
        session.add(ContentRecord(
            id="b" * 32, source_type="text", title="测试草稿", detail="手工投喂 · 文字",
            source_url="", text_artifact_id=artifact_id, text_path=str(path),
            preview="一段草稿正文。", char_count=6,
        ))
        session.add(ContentDraft(
            content_id="b" * 32, status="succeeded", attempts=1,
            skill_id="draft.spark", skill_version="1.0.1",
            output_json=json.dumps(DRAFT["result"], ensure_ascii=False),
        ))
        session.commit()
    return app


def test_publish_status_and_api_publish(publish_app, tmp_path):
    app = publish_app
    with TestClient(app, headers=AUTH) as client:
        status = client.get("/api/publish/status")
        assert status.status_code == 200
        assert status.json()["provider"] == "local"

        published = client.post(f"/api/content/{'b' * 32}/publish")
        assert published.status_code == 200
        body = published.json()
        assert body["provider"] == "local"
        assert (tmp_path / "exports" / body["doc_id"]).is_file()
        assert client.post(f"/api/content/{'c' * 32}/publish").status_code == 409


@pytest.mark.asyncio
async def test_publish_service_rejects_drafts_without_a_result(tmp_path):
    class EmptyDrafts:
        def get(self, content_id):
            return {"status": "pending", "result": None}

        def latest_result(self):
            return None

    class NoopContent:
        def get_item(self, content_id):
            return ITEM

    service = PublishService(EmptyDrafts(), NoopContent(), LocalPublisher(tmp_path))
    with pytest.raises(PublishUnavailable):
        await service.publish_content("x")
    with pytest.raises(PublishUnavailable):
        await service.publish_latest()


def test_feishu_blocks_skip_the_duplicate_title_and_drop_markdown_bold():
    document = render_draft(ITEM, DRAFT)
    blocks = blocks_for_document(document)
    assert all(block["block_type"] != 3 for block in blocks)
    ordered = [block for block in blocks if block["block_type"] == 13]
    assert ordered and "**" not in ordered[0]["ordered"]["elements"][0]["text_run"]["content"]
    footer = blocks[-1]["bullet"]["elements"][0]["text_run"]["content"]
    assert footer.startswith("生成时间：")


class FakeService:
    def __init__(self, available=True):
        self.available = available
        self.published = []

    def status(self):
        return {"provider": "local", "available": self.available, "detail": ""}

    async def publish_content(self, content_id):
        self.published.append(content_id)
        return {"provider": "local", "url": "data/exports/x.md", "title": "测试草稿", "doc_id": "x.md"}


class FakeNotifier:
    def __init__(self):
        self.sent = []

    async def send(self, text):
        self.sent.append(text)


@pytest.mark.asyncio
async def test_auto_publisher_publishes_and_notifies():
    service, notifier = FakeService(), FakeNotifier()
    publisher = AutoPublisher(service, notifier)
    await publisher.on_draft_ready("abc")
    assert service.published == ["abc"]
    assert "data/exports/x.md" in notifier.sent[0]
    assert "测试草稿" in notifier.sent[0]


@pytest.mark.asyncio
async def test_auto_publisher_stays_quiet_when_the_target_is_unavailable():
    service, notifier = FakeService(available=False), FakeNotifier()
    await AutoPublisher(service, notifier).on_draft_ready("abc")
    assert service.published == []
    assert notifier.sent == []


@pytest.mark.asyncio
async def test_publish_is_not_repeated_for_the_same_result():
    class Drafts:
        def __init__(self):
            self.recorded = []

        def get(self, content_id):
            return {"status": "succeeded", "result": {"creation": {"title": "测试"}},
                    "published_url": "https://feishu.cn/docx/old", "published_provider": "feishu_docs"}

        def mark_published(self, content_id, url, provider):
            self.recorded.append((content_id, url, provider))

    class CountingPublisher:
        name = "feishu_docs"

        def __init__(self):
            self.calls = 0

        def status(self):
            return {"provider": self.name, "available": True, "detail": ""}

        async def publish(self, document):
            self.calls += 1

    drafts, publisher = Drafts(), CountingPublisher()
    service = PublishService(drafts, object(), publisher)
    published = await service.publish_content("x")
    assert published["url"] == "https://feishu.cn/docx/old"
    assert publisher.calls == 0
    assert drafts.recorded == []


@pytest.mark.asyncio
async def test_concurrent_publish_creates_one_document():
    import asyncio

    class Drafts:
        def __init__(self):
            self.row = {"status": "succeeded", "result": {"creation": {"title": "T"}},
                        "published_url": "", "published_provider": ""}

        def get(self, content_id):
            return dict(self.row)

        def mark_published(self, content_id, url, provider):
            self.row["published_url"] = url
            self.row["published_provider"] = provider

    class SlowPublisher:
        name = "feishu_docs"

        def __init__(self):
            self.calls = 0

        def status(self):
            return {"provider": self.name, "available": True, "detail": ""}

        async def publish(self, document):
            self.calls += 1
            await asyncio.sleep(0.05)
            return PublishedDoc(provider=self.name, url="https://feishu.cn/docx/one",
                                title=document.title, doc_id="one")

    class Content:
        def get_item(self, content_id):
            return ITEM

        def read_text(self, content_id):
            return "原文一行\n# 看起来像标题的一行"

    publisher = SlowPublisher()
    service = PublishService(Drafts(), Content(), publisher)
    results = await asyncio.gather(service.publish_content("x"), service.publish_content("x"))
    assert publisher.calls == 1
    assert {result["url"] for result in results} == {"https://feishu.cn/docx/one"}


def test_rendered_document_carries_the_original_text():
    document = render_draft(ITEM, DRAFT, "我投一万广告只卖一万。\n后来才明白信任复制不了。")
    assert "## 原文" in document.markdown
    assert "我投一万广告只卖一万。" in document.markdown
    assert "后来才明白信任复制不了。" in document.markdown


def test_original_lines_are_not_parsed_as_markdown():
    document = render_draft(ITEM, DRAFT, "# 这行是原文不是标题\n1. 也不是列表")
    blocks = blocks_for_document(document)
    raw_blocks = [b for b in blocks if b["block_type"] == 2]
    contents = [b["text"]["elements"][0]["text_run"]["content"] for b in raw_blocks]
    assert "# 这行是原文不是标题" in contents
    assert "1. 也不是列表" in contents
    assert not any(b["block_type"] in (3, 13) and "这行是原文" in str(b) for b in blocks)


@pytest.mark.asyncio
async def test_feishu_publisher_falls_back_when_the_folder_is_not_shared():
    from types import SimpleNamespace

    import httpx

    from twin.feishu.client import FeishuClient

    seen = []

    async def respond(request):
        if request.url.path == "/oauth/v3/token":
            return httpx.Response(200, json={"code": 0, "access_token": "t", "expires_in": 7200})
        raw = await request.aread()
        body = json.loads(raw) if raw else {}
        if request.url.path == "/open-apis/docx/v1/documents":
            seen.append(body)
            if "folder_token" in body:
                return httpx.Response(403, json={"code": 1770040, "msg": "no permission"})
            return httpx.Response(200, json={"code": 0, "data": {"document": {"document_id": "doc1"}}})
        return httpx.Response(200, json={"code": 0})

    client = FeishuClient("cli_x", "secret", http=httpx.AsyncClient(transport=httpx.MockTransport(respond)))
    settings = SimpleNamespace(feishu_doc_folder_token="folder", feishu_owner_open_id="ou_x")
    publisher = FeishuDocsPublisher(client, settings=settings)
    try:
        document = await publisher.publish(DraftDocument(title="标题", markdown="# 标题\n\n正文"))
    finally:
        await client.close()
    assert document.url.endswith("/doc1")
    assert "folder_token" in seen[0]
    assert "folder_token" not in seen[1]


class FailingService(FakeService):
    async def publish_content(self, content_id):
        raise PublishError("飞书文档创建 failed (HTTP 403, Feishu code 1770040)")


@pytest.mark.asyncio
async def test_auto_publisher_notifies_when_publish_fails():
    notifier = FakeNotifier()
    await AutoPublisher(FailingService(), notifier).on_draft_ready("abc")
    assert notifier.sent
    assert "发布失败" in notifier.sent[0]
    assert "1770040" in notifier.sent[0]
