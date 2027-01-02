"""Command line entry point."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import logging
import signal
import sys

import uvicorn

from internagent.api.security import admin_token
from internagent.db.session import backup, migrate
from internagent.logs import setup_logging
from internagent.pipeline.worker import WorkerPool
from internagent.security.urls import is_loopback_host
from internagent.settings import get_settings
from internagent.upgrade import upgrade

log = logging.getLogger("internagent")


async def _run(api: bool, worker: bool) -> None:
    from internagent.api.app import create_app

    settings = get_settings()
    migrate()
    upgrade()
    tasks: list[asyncio.Task[None]] = []
    pool = WorkerPool() if worker else None
    server = None
    if api:
        if not is_loopback_host(settings.host):
            log.warning("listening on a non-local address; put HTTPS in front and set INTERNAGENT_COOKIE_SECURE=true")
        server = uvicorn.Server(
            uvicorn.Config(create_app(), host=settings.host, port=settings.port, log_config=None, server_header=False)
        )
        server.install_signal_handlers = lambda: None  # type: ignore[attr-defined]
        server.capture_signals = contextlib.nullcontext  # type: ignore[method-assign, assignment]
        tasks.append(asyncio.create_task(server.serve()))
        print(f"Dashboard: http://{settings.host}:{settings.port}   (login token: run `internagent token`)")
    if pool:
        tasks.append(asyncio.create_task(pool.run()))

    def stop() -> None:
        if pool:
            pool.shutdown()
        if server:
            server.should_exit = True

    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop)
        except NotImplementedError:  # Windows
            signal.signal(sig, lambda *_: loop.call_soon_threadsafe(stop))
    done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    stop()
    await asyncio.gather(*tasks)
    for t in done:
        t.result()


def main() -> None:
    parser = argparse.ArgumentParser(prog="internagent", description="Personal internship application agent")
    sub = parser.add_subparsers(dest="command", required=True)
    for name, text in {
        "serve": "run the dashboard and the worker together",
        "api": "run only the dashboard",
        "worker": "run only the background worker",
        "token": "print the dashboard login token",
        "migrate": "create or upgrade the database",
        "backup": "write a database backup now",
        "new-key": "print a fresh encryption key for INTERNAGENT_SECRET_KEY",
    }.items():
        sub.add_parser(name, help=text)
    command = parser.parse_args().command
    if command == "new-key":
        from cryptography.fernet import Fernet

        print(Fernet.generate_key().decode())
        return
    setup_logging(get_settings().log_level)
    if command == "token":
        print(admin_token())
    elif command == "migrate":
        migrate()
    elif command == "backup":
        path = backup()
        print(path or "PostgreSQL: use pg_dump (see README)")
        sys.exit(0)
    else:
        asyncio.run(_run(command in ("serve", "api"), command in ("serve", "worker")))


if __name__ == "__main__":
    main()
