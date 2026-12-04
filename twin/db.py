from typing import Optional

from sqlalchemy import create_engine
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


def get_session():
    if SessionLocal is None:
        raise RuntimeError("init_engine() must be called before get_session()")
    session = SessionLocal()
    try:
        yield session
    finally:
        session.close()
