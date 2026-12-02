"""Async DB engine: SQLite (WAL) locally, Postgres (e.g. Neon) in hosted deploys (SRS §6.1; Choices.md Plan A)."""
from __future__ import annotations

import os
from collections.abc import AsyncIterator
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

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


def is_sqlite(url: str) -> bool:
    return url.startswith("sqlite")


def normalize_url(url: str) -> tuple[str, dict]:
    """Accept the plain `postgres://` / `postgresql://...?sslmode=require` string Neon/Render give you
    and turn it into an asyncpg URL. asyncpg rejects libpq-only query params, so they become connect_args."""
    if is_sqlite(url):
        return url, {}
    parts = urlsplit(url)
    scheme = parts.scheme
    if scheme in ("postgres", "postgresql", "postgresql+psycopg", "postgresql+psycopg2"):
        scheme = "postgresql+asyncpg"
    query = dict(parse_qsl(parts.query))
    connect_args: dict = {}
    sslmode = query.pop("sslmode", None)
    query.pop("channel_binding", None)
    if sslmode in ("require", "verify-ca", "verify-full"):
        connect_args["ssl"] = True
    elif sslmode == "disable":
        connect_args["ssl"] = False
    return urlunsplit((scheme, parts.netloc, parts.path, urlencode(query), parts.fragment)), connect_args


def init_engine(url: str) -> AsyncEngine:
    if is_sqlite(url):
        _ensure_dir(url)
        engine = create_async_engine(url, future=True)

        @event.listens_for(engine.sync_engine, "connect")
        def _set_pragmas(dbapi_conn, _record):  # noqa: ANN001
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA journal_mode=WAL;")
            cur.execute("PRAGMA synchronous=NORMAL;")
            cur.execute("PRAGMA foreign_keys=ON;")
            cur.close()
    else:
        url, connect_args = normalize_url(url)
        # Neon suspends idle compute and drops connections: pre-ping + recycle keep the pool healthy.
        engine = create_async_engine(url, future=True, pool_pre_ping=True, pool_recycle=240,
                                     pool_size=5, max_overflow=5, connect_args=connect_args)

    db.engine = engine
    db.sessionmaker = async_sessionmaker(engine, expire_on_commit=False)
    return engine


async def create_all() -> None:
    from app import models  # noqa: F401  (register tables)

    assert db.engine is not None
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)


async def drop_all() -> None:
    """Test helper for shared (Postgres) test databases."""
    from app import models  # noqa: F401

    assert db.engine is not None
    async with db.engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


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
