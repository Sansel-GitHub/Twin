from typing import Optional

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import declarative_base, sessionmaker

Base = declarative_base()

_engine: Optional[Engine] = None
SessionLocal = None
# 默认 DELETE 日志下写事务会挡住所有读；多个页面轮询 + 后台 worker 写库时，
# 请求会先占满连接池再排队 30 秒，最终整个事件循环卡死。WAL 让读写互不阻塞。
SQLITE_PRAGMAS = (
    "PRAGMA journal_mode=WAL",
    "PRAGMA synchronous=NORMAL",
    "PRAGMA busy_timeout=15000",
)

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

# Tools 广场下线后留下的死列；留着会让后来者以为功能类型里还有 tool。
REMOVED_COLUMNS = {
    "gateway_features": ("tool_id",),
}


def init_engine(db_url: str) -> Engine:
    global _engine, SessionLocal
    sqlite = db_url.startswith("sqlite")
    connect_args = {"check_same_thread": False, "timeout": 15} if sqlite else {}
    options = {}
    if sqlite:
        # 单机 SQLite 也允许并发页面轮询：池子过小会把毫秒级读放大成 30 秒等待。
        options = {"pool_size": 10, "max_overflow": 20, "pool_timeout": 10}
    _engine = create_engine(db_url, connect_args=connect_args, future=True, **options)
    if sqlite:
        event.listen(_engine, "connect", _sqlite_on_connect)
    SessionLocal = sessionmaker(bind=_engine, expire_on_commit=False, future=True)
    return _engine


def _sqlite_on_connect(connection, record) -> None:
    cursor = connection.cursor()
    try:
        for pragma in SQLITE_PRAGMAS:
            cursor.execute(pragma)
    finally:
        cursor.close()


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
    for table, names in REMOVED_COLUMNS.items():
        if table not in tables:
            continue
        columns = {column["name"] for column in inspect(_engine).get_columns(table)}
        for name in names:
            if name in columns:
                with _engine.begin() as connection:
                    connection.execute(text(f"ALTER TABLE {table} DROP COLUMN {name}"))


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
