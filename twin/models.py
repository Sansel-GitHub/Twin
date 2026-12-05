import uuid
from datetime import datetime, timezone

from sqlalchemy import Boolean, Column, DateTime, Integer, String, Text

from twin.db import Base


def _uuid() -> str:
    return uuid.uuid4().hex


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Task(Base):
    __tablename__ = "tasks"

    id = Column(String(32), primary_key=True, default=_uuid)
    type = Column(String(32), nullable=False, index=True)
    status = Column(String(16), nullable=False, default="queued", index=True)
    stage = Column(String(32), nullable=False, default="queued")
    title = Column(String(200), nullable=False, default="")
    input_json = Column(Text, nullable=False, default="{}")
    output_json = Column(Text, nullable=False, default="{}")
    error = Column(Text, nullable=True)
    attempts = Column(Integer, nullable=False, default=0)
    created_at = Column(DateTime, nullable=False, default=_now)
    updated_at = Column(DateTime, nullable=False, default=_now, onupdate=_now)


class Item(Base):
    __tablename__ = "items"

    id = Column(String(32), primary_key=True, default=_uuid)
    kind = Column(String(20), nullable=False, index=True)
    namespace = Column(String(20), nullable=False, default="me", index=True)
    title = Column(String(300), nullable=False, default="")
    source = Column(String(50), nullable=False, default="feishu")
    source_url = Column(String(1000), nullable=False, default="")
    content_path = Column(String(500), nullable=False, default="")
    # received → parsed → cleaned → tagged → embedded → indexed
    status = Column(String(20), nullable=False, default="received", index=True)
    meta_json = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime, nullable=False, default=_now)
    updated_at = Column(DateTime, nullable=False, default=_now, onupdate=_now)


class ModelRoute(Base):
    __tablename__ = "model_routes"

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_type = Column(String(32), nullable=False, unique=True, index=True)
    primary_model = Column(String(100), nullable=False)
    fallback_models = Column(Text, nullable=False, default="[]")
    params_json = Column(Text, nullable=False, default="{}")
    updated_at = Column(DateTime, nullable=False, default=_now, onupdate=_now)


class GatewayCall(Base):
    __tablename__ = "gateway_calls"

    id = Column(Integer, primary_key=True)
    provider = Column(String(30), nullable=False)
    model = Column(String(200), nullable=False)
    operation = Column(String(24), nullable=False)
    status = Column(Integer, nullable=False)
    duration_ms = Column(Integer, nullable=False)
    prompt_tokens = Column(Integer, nullable=True)
    completion_tokens = Column(Integer, nullable=True)
    total_tokens = Column(Integer, nullable=True)
    created_at = Column(DateTime, nullable=False, default=_now)


class GatewayFeature(Base):
    __tablename__ = "gateway_features"

    slug = Column(String(32), primary_key=True)
    label = Column(String(80), nullable=False)
    kind = Column(String(16), nullable=False)
    tool_id = Column(String(90), nullable=True)
    system_prompt = Column(Text, nullable=False, default="")
    enabled = Column(Boolean, nullable=False, default=True)
