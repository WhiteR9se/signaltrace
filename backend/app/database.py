"""Async SQLite engine in WAL mode (SRS §6.1, Phase 1 task 1)."""
from __future__ import annotations

import os
from collections.abc import AsyncIterator

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import DeclarativeBase


class Base(DeclarativeBase):
    pass


class _DB:
    engine: AsyncEngine | None = None
    sessionmaker: async_sessionmaker[AsyncSession] | None = None


db = _DB()


def _ensure_dir(url: str) -> None:
    prefix = "sqlite+aiosqlite:///"
    if url.startswith(prefix):
        path = url[len(prefix):]
        if path and path != ":memory:":
            os.makedirs(os.path.dirname(os.path.abspath(path)), exist_ok=True)


def init_engine(url: str) -> AsyncEngine:
    _ensure_dir(url)
    engine = create_async_engine(url, future=True)

    @event.listens_for(engine.sync_engine, "connect")
    def _set_pragmas(dbapi_conn, _record):  # noqa: ANN001
        cur = dbapi_conn.cursor()
        cur.execute("PRAGMA journal_mode=WAL;")
        cur.execute("PRAGMA synchronous=NORMAL;")
        cur.execute("PRAGMA foreign_keys=ON;")
        cur.close()

    db.engine = engine
    db.sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    return engine


async def create_all() -> None:
    from app import models  # noqa: F401  (register tables)

    assert db.engine is not None
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def dispose() -> None:
    if db.engine is not None:
        await db.engine.dispose()
    db.engine = None
    db.sessionmaker = None


def session() -> AsyncSession:
    assert db.sessionmaker is not None, "database not initialised"
    return db.sessionmaker()


async def get_session() -> AsyncIterator[AsyncSession]:
    async with session() as s:
        yield s
