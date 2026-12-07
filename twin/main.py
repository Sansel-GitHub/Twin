import logging
from contextlib import asynccontextmanager
from typing import Optional

import httpx
from fastapi import FastAPI
from sqlalchemy import select

from twin import __version__, db
from twin.api import admin as admin_api
from twin.api import chat as chat_api
from twin.api import collections as collections_api
from twin.api import content as content_api
from twin.api import creation as creation_api
from twin.api import events as events_api
from twin.api import features as features_api
from twin.api import feishu, health
from twin.api import gateway as gateway_api
from twin.api import mcp as mcp_api
from twin.api import routes as routes_api
from twin.api import skills as skills_api
from twin.api import tasks as tasks_api
from twin.api import tools as tools_api
from twin.chat import ChatService
from twin.chat_media import ChatMediaService
from twin.collection_service import CollectionService
from twin.config import Settings
from twin.content import ContentService
from twin.creation import CreationService
from twin.drafts import DraftService
from twin.events import EventBus
from twin.features import DEFAULT_FEATURES
from twin.feishu.client import FeishuClient
from twin.feishu.workflow import RecordingWorkflow
from twin.gateway import GatewayClient
from twin.ingest import ContentIngestService
from twin.knowledge import KnowledgeStore
from twin.mcp_client import McpServerService
from twin.model_gateway import ModelGateway
from twin.models import ModelRoute
from twin.publish import AutoPublisher, FeishuNotifier, PublishService, build_publisher
from twin.skills.runner import SkillRunner
from twin.skills.service import SkillService
from twin.tasks import TaskService
from twin.tools.service import ToolService

logger = logging.getLogger("twin")

def _model_pool(settings: Settings):
    return {
        "local_embed": settings.local_embed_model,
        "local_chat": settings.local_chat_model,
        "cloud_chat": settings.cloud_chat_model,
    }


def _seed_routes(settings: Settings) -> None:
    pool = _model_pool(settings)
    session = db.new_session()
    try:
        for task_type, (_, _, key) in DEFAULT_FEATURES.items():
            exists = session.execute(
                select(ModelRoute).where(ModelRoute.task_type == task_type)
            ).scalar_one_or_none()
            if exists is None:
                session.add(
                    ModelRoute(task_type=task_type, primary_model=pool[key])
                )
        session.commit()
    finally:
        session.close()


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    settings = settings or Settings.from_env()
    settings.ensure_dirs()
    db.init_engine(settings.db_url)
    db.create_all()

    bus = EventBus()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        _seed_routes(settings)
        if settings.qdrant_enabled:
            try:
                app.state.knowledge.ensure_namespaces()
            except Exception as exc:  # 向量库故障不阻断服务启动
                logger.warning("qdrant init failed: %s", exc)
        try:
            async with (app.state.tools.worker(), app.state.recordings.worker(),
                        app.state.skills.worker(), app.state.content.worker(),
                        app.state.drafts.worker()):
                yield
        finally:
            app.state.knowledge.close()
            await app.state.recordings.client.close()
            await app.state.gateway.close()
            if app.state.model_gateway is not None:
                await app.state.model_gateway.close()

    app = FastAPI(title="Twin", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.bus = bus
    app.state.task_service = TaskService(bus)
    app.state.tools = ToolService(settings.tools_dir, db.SessionLocal, app.state.task_service)
    app.state.mcp_servers = McpServerService(db.SessionLocal)
    app.state.ingest = ContentIngestService(app.state.tools, app.state.mcp_servers)
    app.state.recordings = RecordingWorkflow(settings.data_dir, app.state.tools,
                                             FeishuClient(settings.feishu_app_id, settings.feishu_app_secret))
    app.state.recordings.mcp = app.state.mcp_servers
    app.state.recordings.ingest = app.state.ingest
    if settings.use_embedded_gateway:
        app.state.model_gateway = ModelGateway(settings, db.SessionLocal)
        app.state.gateway = GatewayClient("http://127.0.0.1", transport=httpx.ASGITransport(app=app))
    else:
        app.state.model_gateway = None
        app.state.gateway = GatewayClient(settings.gateway_base_url, settings.gateway_api_key)
    app.state.recordings.gateway = app.state.gateway
    app.state.recordings.chat_model = settings.local_chat_model
    app.state.skills = SkillService(
        settings.skills_dir, db.SessionLocal, app.state.task_service,
        SkillRunner(app.state.gateway, app.state.model_gateway, settings.local_chat_model),
        app.state.tools.artifacts, settings.data_dir,
    )
    app.state.content = ContentService(app.state.tools, settings.data_dir, app.state.skills)
    app.state.drafts = DraftService(db.SessionLocal, app.state.skills, settings.data_dir)
    app.state.collections = CollectionService(db.SessionLocal, app.state.content,
                                              on_tags_changed=app.state.drafts.on_tags_changed)
    app.state.recordings.collections = app.state.collections
    app.state.recordings.content = app.state.content
    app.state.publish = PublishService(
        app.state.drafts, app.state.content,
        build_publisher(settings, app.state.recordings.client),
    )
    app.state.recordings.publish = app.state.publish
    app.state.drafts.on_ready = AutoPublisher(
        app.state.publish,
        FeishuNotifier(app.state.recordings.client, settings.feishu_owner_open_id),
        enabled=settings.draft_autopublish,
    ).on_draft_ready
    app.state.creation = CreationService(db.SessionLocal, app.state.content, app.state.collections)
    app.state.chat_media = ChatMediaService(db.SessionLocal, app.state.tools.artifacts,
                                            app.state.ingest)
    app.state.chat = ChatService(db.SessionLocal, settings, app.state.gateway,
                                 app.state.model_gateway, app.state.chat_media)
    app.state.chat_media.backfill_content()
    app.state.knowledge = KnowledgeStore(
        settings.qdrant_path, settings.qdrant_enabled
    )

    for router in (
        health.router,
        gateway_api.router,
        features_api.router,
        tasks_api.router,
        routes_api.router,
        events_api.router,
        tools_api.router,
        skills_api.router,
        feishu.router,
        content_api.router,
        collections_api.router,
        creation_api.router,
        chat_api.router,
        admin_api.router,
        mcp_api.router,
    ):
        app.include_router(router)

    return app


app = create_app()
