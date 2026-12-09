import uuid
from datetime import datetime
from typing import Optional

from sqlalchemy import Boolean, Column, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from twin.clock import utc_now
from twin.db import Base


def _uuid() -> str:
    return uuid.uuid4().hex


class Task(Base):
    __tablename__ = "tasks"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    type: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued", index=True)
    stage: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    input_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    output_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now, onupdate=utc_now)


class Item(Base):
    """一篇语料文档（PRD v0.3 的 corpus_doc）。"""

    __tablename__ = "items"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    # kind = 性质（story / stance / fact），namespace = 来源（me / books / method / benchmark）
    kind: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    namespace: Mapped[str] = mapped_column(String(20), nullable=False, default="me", index=True)
    title: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    source: Mapped[str] = mapped_column(String(50), nullable=False, default="feishu")
    source_url: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    content_path: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    # received → parsed → cleaned → tagged → embedded → indexed
    status: Mapped[str] = mapped_column(String(20), nullable=False, default="received", index=True)
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="", index=True)
    meta_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now, onupdate=utc_now)


class Chunk(Base):
    """文档切出来的一块（PRD v0.3 的 corpus_chunk）。"""

    __tablename__ = "chunks"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    item_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    ordinal: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False, default="", index=True)
    char_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    embedding_model: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    point_id: Mapped[str] = mapped_column(String(64), nullable=False, default="", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)


class ModelRoute(Base):
    __tablename__ = "model_routes"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    task_type: Mapped[str] = mapped_column(String(32), nullable=False, unique=True, index=True)
    primary_model: Mapped[str] = mapped_column(String(100), nullable=False)
    fallback_models: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    params_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now, onupdate=utc_now)


class GatewayCall(Base):
    __tablename__ = "gateway_calls"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    provider: Mapped[str] = mapped_column(String(30), nullable=False)
    model: Mapped[str] = mapped_column(String(200), nullable=False)
    operation: Mapped[str] = mapped_column(String(24), nullable=False)
    status: Mapped[int] = mapped_column(Integer, nullable=False)
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    prompt_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    completion_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    total_tokens: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)


class GatewayFeature(Base):
    __tablename__ = "gateway_features"

    slug: Mapped[str] = mapped_column(String(32), primary_key=True)
    label: Mapped[str] = mapped_column(String(80), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    system_prompt: Mapped[str] = mapped_column(Text, nullable=False, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)


class StructureCard(Base):
    """对标拆解出的结构卡（PRD v0.3 §7.2）。没有 metrics 的卡不能进 active。"""

    __tablename__ = "structure_cards"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    slug: Mapped[str] = mapped_column(String(60), nullable=False, unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    source_kind: Mapped[str] = mapped_column(String(20), nullable=False, default="own")
    platform: Mapped[str] = mapped_column(String(20), nullable=False, default="douyin")
    duration_sec: Mapped[int] = mapped_column(Integer, nullable=False, default=90)
    word_count: Mapped[int] = mapped_column(Integer, nullable=False, default=450)
    hook_type: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    hook_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    beats: Mapped[int] = mapped_column(Integer, nullable=False, default=5)
    evidence_types: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    ending_type: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    metrics_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    hypothesis: Mapped[str] = mapped_column(Text, nullable=False, default="")
    # candidate | active | retired
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="candidate")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)


class Brief(Base):
    """一次写作简报（PRD v0.3 §5.2）。"""

    __tablename__ = "briefs"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    topic: Mapped[str] = mapped_column(String(300), nullable=False, default="")
    goal_level: Mapped[str] = mapped_column(String(16), nullable=False, default="trust")
    platform: Mapped[str] = mapped_column(String(20), nullable=False, default="douyin")
    card_id: Mapped[str] = mapped_column(String(32), nullable=False, default="", index=True)
    stance_ids: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    evidence_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    path: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)


class ContentRecord(Base):
    """一段由本机 MCP 工具处理出来的文字，以及它的流量分析结果。"""

    __tablename__ = "content_records"

    # 记录 ID 使用产出文字的 tool.run 任务 ID，天然去重。
    id: Mapped[str] = mapped_column(String(32), primary_key=True)
    parent_task_id: Mapped[str] = mapped_column(String(32), nullable=False, default="", index=True)
    source_type: Mapped[str] = mapped_column(String(16), nullable=False, default="text", index=True)
    title: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    detail: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    source_url: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    text_artifact_id: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    text_path: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    preview: Mapped[str] = mapped_column(Text, nullable=False, default="")
    char_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    duration_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    source_time: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now, index=True)
    # pending | running | succeeded | failed
    analysis_status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending", index=True)
    analysis_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    analysis_model: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    analysis_skill: Mapped[str] = mapped_column(String(90), nullable=False, default="")
    analysis_skill_version: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    analysis_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    analysis_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    analysis_task_id: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now, onupdate=utc_now)


class MCPServer(Base):
    """Twin 作为 MCP Client 连接的外部服务。"""

    __tablename__ = "mcp_servers"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    name: Mapped[str] = mapped_column(String(60), nullable=False, unique=True, index=True)
    label: Mapped[str] = mapped_column(String(160), nullable=False, default="")
    # stdio | http
    transport: Mapped[str] = mapped_column(String(16), nullable=False, default="stdio")
    command: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    args_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    cwd: Mapped[str] = mapped_column(String(500), nullable=False, default="")
    env_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    url: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # unchecked | ready | error | disabled
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="unchecked")
    last_error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    tools_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now, onupdate=utc_now)


class ContentCreation(Base):
    """内容归类（我的创作 / 草稿灵感等）与我的创作平台数据。"""

    __tablename__ = "content_creations"

    content_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    tags_json: Mapped[str] = mapped_column(Text, nullable=False, default="[]")
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    views: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    likes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    favorites: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    comments: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metrics_updated_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now, onupdate=utc_now)


class Conversation(Base):
    """Web AI 对话会话。与飞书任务解耦，独立保存。"""

    __tablename__ = "conversations"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    title: Mapped[str] = mapped_column(String(200), nullable=False, default="新对话")
    model: Mapped[str] = mapped_column(String(100), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now, onupdate=utc_now)


class ChatMessage(Base):
    """Web AI 对话消息。"""

    __tablename__ = "chat_messages"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    conversation_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)


class ChatAttachment(Base):
    """Web 对话里的图片/音频/视频/链接，以及 MCP 产出的文字。"""

    __tablename__ = "chat_attachments"

    id: Mapped[str] = mapped_column(String(32), primary_key=True, default=_uuid)
    conversation_id: Mapped[str] = mapped_column(String(32), nullable=False, index=True)
    message_id: Mapped[str] = mapped_column(String(32), nullable=False, default="", index=True)
    kind = Column(String(16), nullable=False, default="file")  # image|audio|video|link
    filename: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    source_url: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    artifact_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    content_id: Mapped[str] = mapped_column(String(32), nullable=False, default="", index=True)
    transcript: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)


class ContentDraft(Base):
    """一条草稿灵感的「闪光点 + 初稿」拆解，与 ContentRecord 一对一。

    单独成表而不是给 content_records 再加一组 analysis_* 列：草稿拆解是另一套判断方法，
    状态、版本和重试都按自己的节奏走，混在一起会让内容表继续长成杂物间。
    """

    __tablename__ = "content_drafts"

    content_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending", index=True)
    skill_id: Mapped[str] = mapped_column(String(90), nullable=False, default="")
    skill_version: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    output_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    error: Mapped[Optional[str]] = mapped_column(Text, nullable=True)
    task_id: Mapped[str] = mapped_column(String(32), nullable=False, default="")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    published_url: Mapped[str] = mapped_column(String(1000), nullable=False, default="")
    published_provider: Mapped[str] = mapped_column(String(40), nullable=False, default="")
    published_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now, onupdate=utc_now)

class ConnectorCredential(Base):
    """外部连接器的凭据；Secret 加密后落库，环境变量只做兜底。"""

    __tablename__ = "connector_credentials"

    platform: Mapped[str] = mapped_column(String(32), primary_key=True)
    app_id: Mapped[str] = mapped_column(String(200), nullable=False, default="")
    secret_enc: Mapped[str] = mapped_column(Text, nullable=False, default="")
    owner_open_id: Mapped[str] = mapped_column(String(120), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=utc_now, onupdate=utc_now)
