import logging
from contextlib import asynccontextmanager
from typing import Optional

from fastapi import FastAPI
from sqlalchemy import select

from twin import __version__, db
from twin.api import events as events_api
from twin.api import feishu, health
from twin.api import routes as routes_api
from twin.api import tasks as tasks_api
from twin.config import Settings
from twin.events import EventBus
from twin.gateway import GatewayClient
from twin.knowledge import KnowledgeStore
from twin.models import ModelRoute
from twin.tasks import TaskService

logger = logging.getLogger("twin")

# 任务类型 → 默认模型来源（后台可用下拉框覆盖，PRD 9.2）
DEFAULT_ROUTES = [
    ("embedding", "local_embed"),
    ("clean", "local_chat"),
    ("tag", "local_chat"),
    ("create", "cloud_chat"),
    ("strategize", "cloud_chat"),
    ("maintain", "cloud_chat"),
]


def _model_pool(settings: Settings):
    return {
        "local_embed": settings.local_embed_model,
        "local_chat": settings.local_chat_model,
        "cloud_chat": settings.cloud_chat_model,
    }


def _seed_routes(settings: Settings) -> None:
    pool = _model_pool(settings)
    session = db.SessionLocal()
    try:
        for task_type, key in DEFAULT_ROUTES:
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
        yield
        await app.state.gateway.close()

    app = FastAPI(title="Twin", version=__version__, lifespan=lifespan)
    app.state.settings = settings
    app.state.bus = bus
    app.state.task_service = TaskService(bus)
    app.state.gateway = GatewayClient(
        settings.gateway_base_url, settings.gateway_api_key
    )
    app.state.knowledge = KnowledgeStore(
        settings.qdrant_path, settings.qdrant_enabled
    )

    for router in (
        health.router,
        tasks_api.router,
        routes_api.router,
        events_api.router,
        feishu.router,
    ):
        app.include_router(router)

    return app


app = create_app()
