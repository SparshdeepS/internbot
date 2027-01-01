"""Single-user authentication and request hardening for the dashboard API."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import time
from urllib.parse import urlsplit

from fastapi import HTTPException, Request, Response
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse

from internagent.config import get_setting, put_setting
from internagent.db.session import session_scope
from internagent.settings import get_settings, read_or_create_secret

COOKIE = "internagent_session"
LIFETIME = 12 * 3600
MAX_BODY = 12 * 1024 * 1024
OPEN_PATHS = {"/api/login", "/api/session", "/api/health", "/api/mail/callback"}
_failures: list[float] = []


def admin_token() -> str:
    settings = get_settings()
    return settings.admin_token or read_or_create_secret(settings.ensure_data_dir() / "admin_token")


def _sign(payload: str) -> str:
    key = hashlib.sha256(b"internagent-session:" + admin_token().encode()).digest()
    return hmac.new(key, payload.encode(), hashlib.sha256).hexdigest()


def _epoch() -> float:
    with session_scope() as s:
        return float(get_setting(s, "sessions_valid_after", 0))


def login(token: str, response: Response) -> None:
    now = time.time()
    _failures[:] = [t for t in _failures if now - t < 300]
    if len(_failures) >= 10:
        raise HTTPException(429, "Too many attempts. Wait five minutes.")
    if not hmac.compare_digest(token.strip().encode(), admin_token().encode()):
        _failures.append(now)
        raise HTTPException(401, "That token is not correct.")
    _failures.clear()
    payload = f"{now:.3f}.{secrets.token_urlsafe(12)}"
    response.set_cookie(
        COOKIE,
        f"{payload}.{_sign(payload)}",
        max_age=LIFETIME,
        httponly=True,
        samesite="strict",
        secure=get_settings().cookie_secure,
        path="/",
    )


def logout(response: Response) -> None:
    """Ends every session, not only the one in this browser."""
    with session_scope() as s:
        put_setting(s, "sessions_valid_after", time.time())
    response.delete_cookie(COOKIE, path="/")


def is_authenticated(request: Request) -> bool:
    payload, _, signature = request.cookies.get(COOKIE, "").rpartition(".")
    if not payload or not hmac.compare_digest(signature, _sign(payload)):
        return False
    issued = float(".".join(payload.split(".")[:2]))
    return time.time() - issued < LIFETIME and issued > _epoch()


class Guard(BaseHTTPMiddleware):
    """Rejects anything unauthenticated, cross-site or oversized before a route runs."""

    async def dispatch(self, request: Request, call_next):
        problem = self._problem(request)
        response = JSONResponse({"detail": problem[1]}, problem[0]) if problem else await call_next(request)
        headers = response.headers
        headers["X-Content-Type-Options"] = "nosniff"
        headers["X-Frame-Options"] = "DENY"
        headers["Referrer-Policy"] = "no-referrer"
        headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
        headers["Content-Security-Policy"] = (
            "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; object-src 'none'; "
            "base-uri 'none'; form-action 'self'; frame-ancestors 'none'"
        )
        if request.url.path.startswith("/api"):
            headers["Cache-Control"] = "no-store"
        return response

    @staticmethod
    def _problem(request: Request) -> tuple[int, str] | None:
        path = request.url.path
        if not path.startswith("/api"):
            return None
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            # A custom header cannot be sent cross-site without a CORS grant, and none is ever given.
            if request.headers.get("x-internagent") != "1":
                return 403, "Missing X-Internagent header."
            origin = request.headers.get("origin")
            if origin and urlsplit(origin).netloc != request.headers.get("host"):
                return 403, "Cross-site request refused."
            length = request.headers.get("content-length")
            if length is None and request.headers.get("transfer-encoding"):
                return 411, "Content-Length is required."
            if length and (not length.isdigit() or int(length) > MAX_BODY):
                return 413, "That is too large."
        if path not in OPEN_PATHS and not is_authenticated(request):
            return 401, "Sign in first."
        return None
