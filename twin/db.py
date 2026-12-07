from typing import Optional

from sqlalchemy import create_engine, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import declarative_base, sessionmaker

Base = declarative_base()

_engine: Optional[Engine] = None
SessionLocal = None

# create_all 不会给已有表加列；这里只做向后兼容的轻量迁移。
ADDED_COLUMNS = {
    "content_drafts": {
        "published_url": "VARCHAR(1000) NOT NULL DEFAULT ''",
        "published_provider": "VARCHAR(40) NOT NULL DEFAULT ''",
        "published_at": "DATETIME",
    },
    "chat_attachments": {
        "content_id": "VARCHAR(32) NOT NULL DEFAULT ''",
    },
    "content_records": {
        "analysis_skill": "VARCHAR(90) NOT NULL DEFAULT ''",
        "analysis_skill_version": "VARCHAR(40) NOT NULL DEFAULT ''",
    },
}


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
    if _engine is None:
        return
    inspector = inspect(_engine)
    tables = set(inspector.get_table_names())
    for table, additions in ADDED_COLUMNS.items():
        if table not in tables:
            continue
        columns = {column["name"] for column in inspector.get_columns(table)}
        for name, definition in additions.items():
            if name in columns:
                continue
            with _engine.begin() as connection:
                connection.execute(text(
                    f"ALTER TABLE {table} ADD COLUMN {name} {definition}"))


def new_session():
    if SessionLocal is None:
        raise RuntimeError("init_engine() must be called before get_session()")
    return SessionLocal()


def get_session():
    if SessionLocal is None:
        raise RuntimeError("init_engine() must be called before get_session()")
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
