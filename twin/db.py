from typing import Optional

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import declarative_base, sessionmaker

Base = declarative_base()

_engine: Optional[Engine] = None
SessionLocal = None


def init_engine(db_url: str) -> Engine:
    global _engine, SessionLocal
    connect_args = {"check_same_thread": False} if db_url.startswith("sqlite") else {}
    _engine = create_engine(db_url, connect_args=connect_args, future=True)
    SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False, future=True)
    return _engine


def create_all() -> None:
    if _engine is None:
        raise RuntimeError("init_engine() must be called before create_all()")
    Base.metadata.create_all(_engine)
    _ensure_columns()


def _ensure_columns() -> None:
    """SQLite 的轻量迁移：create_all 不会给已有表加列。"""
    tables = set(inspect(_engine).get_table_names())
    if "chat_attachments" not in tables:
        return
    columns = {column["name"] for column in inspect(_engine).get_columns("chat_attachments")}
    if "content_id" not in columns:
        with _engine.begin() as connection:
            connection.execute(text(
                "ALTER TABLE chat_attachments ADD COLUMN content_id VARCHAR(32) NOT NULL DEFAULT ''"))


def get_session():
    if SessionLocal is None:
        raise RuntimeError("init_engine() must be called before get_session()")
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
