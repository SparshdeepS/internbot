"""Engine, sessions, migrations and backups."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from functools import lru_cache
from pathlib import Path

from sqlalchemy import Engine, create_engine, event
from sqlalchemy.orm import Session, sessionmaker

from internagent.settings import get_settings


@lru_cache
def get_engine() -> Engine:
    settings = get_settings()
    settings.ensure_data_dir()
    if not settings.is_sqlite:
        return create_engine(settings.db_url, pool_pre_ping=True)
    engine = create_engine(settings.db_url, connect_args={"timeout": 30})

    @event.listens_for(engine, "connect")
    def _pragmas(conn: sqlite3.Connection, _record: object) -> None:
        conn.execute("PRAGMA journal_mode=WAL")
        # FULL, not NORMAL: the submit marker must survive power loss, or a restart could resubmit.
        conn.execute("PRAGMA synchronous=FULL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=30000")

    return engine


@lru_cache
def _factory() -> sessionmaker[Session]:
    return sessionmaker(get_engine(), expire_on_commit=False)


@contextmanager
def session_scope() -> Iterator[Session]:
    """Transaction that commits on success and rolls back on error. Never hold one across an await."""
    session = _factory()()
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


def reset_engine() -> None:
    if get_engine.cache_info().currsize:
        get_engine().dispose()
    _factory.cache_clear()
    get_engine.cache_clear()


def alembic_config():
    from alembic.config import Config

    cfg = Config()
    cfg.set_main_option("script_location", str(Path(__file__).parent.parent / "migrations"))
    return cfg


def migrate() -> None:
    from alembic import command

    command.upgrade(alembic_config(), "head")
    path = get_settings().data_dir / "internagent.db"
    if os.name == "posix" and get_settings().is_sqlite and path.exists():
        path.chmod(0o600)


def backup(keep: int = 7) -> Path | None:
    """Consistent online SQLite backup. PostgreSQL users should schedule pg_dump (see README)."""
    settings = get_settings()
    if not settings.is_sqlite:
        return None
    folder = settings.ensure_data_dir() / "backups"
    folder.mkdir(exist_ok=True, mode=0o700)
    target = folder / f"internagent-{datetime.now():%Y%m%d-%H%M%S}.db"
    source = get_engine().raw_connection()
    try:
        dest = sqlite3.connect(target)
        with dest:
            source.driver_connection.backup(dest)  # type: ignore[union-attr]
        dest.close()
    finally:
        source.close()
    target.chmod(0o600)
    for old in sorted(folder.glob("internagent-*.db"))[: -max(keep, 1)]:
        old.unlink()
    return target
