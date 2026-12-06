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
    """一篇语料文档（PRD v0.3 的 corpus_doc）。"""

    __tablename__ = "items"

    id = Column(String(32), primary_key=True, default=_uuid)
    # kind = 性质（story / stance / fact），namespace = 来源（me / books / method / benchmark）
    kind = Column(String(20), nullable=False, index=True)
    namespace = Column(String(20), nullable=False, default="me", index=True)
    title = Column(String(300), nullable=False, default="")
    source = Column(String(50), nullable=False, default="feishu")
    source_url = Column(String(1000), nullable=False, default="")
    content_path = Column(String(500), nullable=False, default="")
    # received → parsed → cleaned → tagged → embedded → indexed
    status = Column(String(20), nullable=False, default="received", index=True)
    content_hash = Column(String(64), nullable=False, default="", index=True)
    meta_json = Column(Text, nullable=False, default="{}")
    created_at = Column(DateTime, nullable=False, default=_now)
    updated_at = Column(DateTime, nullable=False, default=_now, onupdate=_now)


class Chunk(Base):
    """文档切出来的一块（PRD v0.3 的 corpus_chunk）。"""

    __tablename__ = "chunks"

    id = Column(String(32), primary_key=True, default=_uuid)
    item_id = Column(String(32), nullable=False, index=True)
    ordinal = Column(Integer, nullable=False, default=0)
    text = Column(Text, nullable=False, default="")
    content_hash = Column(String(64), nullable=False, default="", index=True)
    char_count = Column(Integer, nullable=False, default=0)
    embedding_model = Column(String(100), nullable=False, default="")
    point_id = Column(String(64), nullable=False, default="", index=True)
    created_at = Column(DateTime, nullable=False, default=_now)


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


class StructureCard(Base):
    """对标拆解出的结构卡（PRD v0.3 §7.2）。没有 metrics 的卡不能进 active。"""

    __tablename__ = "structure_cards"

    id = Column(String(32), primary_key=True, default=_uuid)
    slug = Column(String(60), nullable=False, unique=True, index=True)
    name = Column(String(120), nullable=False, default="")
    source_kind = Column(String(20), nullable=False, default="own")
    platform = Column(String(20), nullable=False, default="douyin")
    duration_sec = Column(Integer, nullable=False, default=90)
    word_count = Column(Integer, nullable=False, default=450)
    hook_type = Column(String(40), nullable=False, default="")
    hook_text = Column(Text, nullable=False, default="")
    beats = Column(Integer, nullable=False, default=5)
    evidence_types = Column(Text, nullable=False, default="[]")
    ending_type = Column(String(40), nullable=False, default="")
    metrics_json = Column(Text, nullable=False, default="{}")
    hypothesis = Column(Text, nullable=False, default="")
    # candidate | active | retired
    status = Column(String(16), nullable=False, default="candidate")
    created_at = Column(DateTime, nullable=False, default=_now)


class Brief(Base):
    """一次写作简报（PRD v0.3 §5.2）。"""

    __tablename__ = "briefs"

    id = Column(String(32), primary_key=True, default=_uuid)
    topic = Column(String(300), nullable=False, default="")
    goal_level = Column(String(16), nullable=False, default="trust")
    platform = Column(String(20), nullable=False, default="douyin")
    card_id = Column(String(32), nullable=False, default="", index=True)
    stance_ids = Column(Text, nullable=False, default="[]")
    evidence_count = Column(Integer, nullable=False, default=0)
    content = Column(Text, nullable=False, default="")
    path = Column(String(500), nullable=False, default="")
    created_at = Column(DateTime, nullable=False, default=_now)


class ContentRecord(Base):
    """一段由本机 MCP 工具处理出来的文字，以及它的流量分析结果。"""

    __tablename__ = "content_records"

    # 记录 ID 使用产出文字的 tool.run 任务 ID，天然去重。
    id = Column(String(32), primary_key=True)
    parent_task_id = Column(String(32), nullable=False, default="", index=True)
    source_type = Column(String(16), nullable=False, default="text", index=True)
    title = Column(String(500), nullable=False, default="")
    detail = Column(String(500), nullable=False, default="")
    source_url = Column(String(1000), nullable=False, default="")
    text_artifact_id = Column(String(200), nullable=False, default="")
    text_path = Column(String(1000), nullable=False, default="")
    preview = Column(Text, nullable=False, default="")
    char_count = Column(Integer, nullable=False, default=0)
    duration_seconds = Column(Integer, nullable=False, default=0)
    source_time = Column(DateTime, nullable=False, default=_now, index=True)
    # pending | running | succeeded | failed
    analysis_status = Column(String(16), nullable=False, default="pending", index=True)
    analysis_json = Column(Text, nullable=False, default="{}")
    analysis_model = Column(String(120), nullable=False, default="")
    analysis_skill = Column(String(90), nullable=False, default="")
    analysis_skill_version = Column(String(40), nullable=False, default="")
    analysis_error = Column(Text, nullable=True)
    analysis_attempts = Column(Integer, nullable=False, default=0)
    analysis_task_id = Column(String(32), nullable=False, default="")
    created_at = Column(DateTime, nullable=False, default=_now)
    updated_at = Column(DateTime, nullable=False, default=_now, onupdate=_now)


class MCPServer(Base):
    """Twin 作为 MCP Client 连接的外部服务。"""

    __tablename__ = "mcp_servers"

    id = Column(String(32), primary_key=True, default=_uuid)
    name = Column(String(60), nullable=False, unique=True, index=True)
    label = Column(String(160), nullable=False, default="")
    # stdio | http
    transport = Column(String(16), nullable=False, default="stdio")
    command = Column(String(500), nullable=False, default="")
    args_json = Column(Text, nullable=False, default="[]")
    cwd = Column(String(500), nullable=False, default="")
    env_json = Column(Text, nullable=False, default="{}")
    url = Column(String(1000), nullable=False, default="")
    enabled = Column(Boolean, nullable=False, default=True)
    # unchecked | ready | error | disabled
    status = Column(String(16), nullable=False, default="unchecked")
    last_error = Column(Text, nullable=True)
    tools_json = Column(Text, nullable=False, default="[]")
    created_at = Column(DateTime, nullable=False, default=_now)
    updated_at = Column(DateTime, nullable=False, default=_now, onupdate=_now)


class ContentCreation(Base):
    """内容归类（我的创作 / 草稿灵感等）与我的创作平台数据。"""

    __tablename__ = "content_creations"

    content_id = Column(String(32), primary_key=True)
    tags_json = Column(Text, nullable=False, default="[]")
    published_at = Column(DateTime, nullable=True)
    views = Column(Integer, nullable=False, default=0)
    likes = Column(Integer, nullable=False, default=0)
    favorites = Column(Integer, nullable=False, default=0)
    comments = Column(Integer, nullable=False, default=0)
    metrics_updated_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, default=_now)
    updated_at = Column(DateTime, nullable=False, default=_now, onupdate=_now)


class Conversation(Base):
    """Web AI 对话会话。与飞书任务解耦，独立保存。"""

    __tablename__ = "conversations"

    id = Column(String(32), primary_key=True, default=_uuid)
    title = Column(String(200), nullable=False, default="新对话")
    model = Column(String(100), nullable=False, default="")
    created_at = Column(DateTime, nullable=False, default=_now)
    updated_at = Column(DateTime, nullable=False, default=_now, onupdate=_now)


class ChatMessage(Base):
    """Web AI 对话消息。"""

    __tablename__ = "chat_messages"

    id = Column(String(32), primary_key=True, default=_uuid)
    conversation_id = Column(String(32), nullable=False, index=True)
    role = Column(String(16), nullable=False)
    content = Column(Text, nullable=False, default="")
    created_at = Column(DateTime, nullable=False, default=_now)


class ChatAttachment(Base):
    """Web 对话里的图片/音频/视频/链接，以及 MCP 产出的文字。"""

    __tablename__ = "chat_attachments"

    id = Column(String(32), primary_key=True, default=_uuid)
    conversation_id = Column(String(32), nullable=False, index=True)
    message_id = Column(String(32), nullable=False, default="", index=True)
    kind = Column(String(16), nullable=False, default="file")  # image|audio|video|link
    filename = Column(String(255), nullable=False, default="")
    source_url = Column(String(1000), nullable=False, default="")
    artifact_id = Column(String(64), nullable=False, default="")
    content_id = Column(String(32), nullable=False, default="", index=True)
    transcript = Column(Text, nullable=False, default="")
    status = Column(String(16), nullable=False, default="pending")
    error = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, default=_now)
