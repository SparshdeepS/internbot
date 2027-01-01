"""FastAPI application: dashboard API plus the built frontend."""

from __future__ import annotations

import logging
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from sqlalchemy.exc import IntegrityError
from starlette.middleware.trustedhost import TrustedHostMiddleware

from internagent.api.routes import router
from internagent.api.security import Guard
from internagent.db.session import migrate
from internagent.events import InvalidTransition
from internagent.pipeline.review import ReviewError
from internagent.profile.resume_parser import ResumeError
from internagent.security.urls import UnsafeURL
from internagent.settings import get_settings

log = logging.getLogger("internagent.api")
DIST = Path(__file__).parents[3] / "frontend" / "dist"


def create_app() -> FastAPI:
    settings = get_settings()
    migrate()
    app = FastAPI(title="Internship Agent", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(Guard)
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=[h.strip() for h in settings.allowed_hosts.split(",")])
    app.include_router(router)

    def handler(status: int):
        async def handle(_: Request, exc: Exception) -> Response:
            return JSONResponse({"detail": str(exc)}, status)

        return handle

    for kind, status in (
        (ReviewError, 409),
        (InvalidTransition, 409),
        (ResumeError, 422),
        (UnsafeURL, 422),
        (ValueError, 422),
    ):
        app.add_exception_handler(kind, handler(status))

    @app.exception_handler(IntegrityError)
    async def conflict(_: Request, __: Exception) -> Response:
        return JSONResponse({"detail": "That changed at the same moment. Try again."}, 409)

    dist = settings.frontend_dist or DIST
    if (dist / "index.html").exists():
        app.mount("/assets", StaticFiles(directory=dist / "assets"))

        @app.get("/")
        def index() -> FileResponse:
            return FileResponse(dist / "index.html", headers={"Cache-Control": "no-cache"})

        @app.get("/favicon.svg")
        def icon() -> FileResponse:
            return FileResponse(dist / "favicon.svg")

    return app
