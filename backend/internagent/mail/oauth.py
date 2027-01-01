"""OAuth authorization-code flow with PKCE for read-only mailbox access."""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlencode

import httpx
from sqlalchemy.orm import Session

from internagent.config import get_secret, get_setting, load_config, put_secret, put_setting
from internagent.db.session import session_scope
from internagent.discovery.normalize import parse_when
from internagent.mail.classify import Mail

PROVIDERS: dict[str, dict[str, str]] = {
    "gmail": {
        "auth": "https://accounts.google.com/o/oauth2/v2/auth",
        "token": "https://oauth2.googleapis.com/token",
        "scope": "https://www.googleapis.com/auth/gmail.readonly",
    },
    "outlook": {
        "auth": "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
        "token": "https://login.microsoftonline.com/common/oauth2/v2.0/token",
        "scope": "offline_access Mail.Read",
    },
}
_QUERY = "newer_than:{days}d (application OR applying OR interview OR assessment OR internship OR offer)"


class MailError(RuntimeError):
    pass


def authorization_url(session: Session, redirect_uri: str) -> str:
    mail = load_config(session).mail
    if mail.provider == "none" or not mail.client_id:
        raise MailError("choose a mail provider and enter its OAuth client ID first")
    spec, verifier, state = PROVIDERS[mail.provider], secrets.token_urlsafe(48), secrets.token_urlsafe(24)
    put_setting(
        session,
        "mail_oauth",
        {"state": state, "redirect": redirect_uri, "expires": time.time() + 600, "provider": mail.provider},
    )
    put_secret(session, "mail_verifier", verifier)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    return (
        spec["auth"]
        + "?"
        + urlencode(
            {
                "client_id": mail.client_id,
                "redirect_uri": redirect_uri,
                "response_type": "code",
                "scope": spec["scope"],
                "state": state,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "access_type": "offline",
                "prompt": "consent",
            }
        )
    )


async def _token(provider: str, form: dict[str, str], transport: httpx.AsyncBaseTransport | None) -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=20, transport=transport) as client:
        resp = await client.post(PROVIDERS[provider]["token"], data={k: v for k, v in form.items() if v})
    if resp.status_code != 200:
        raise MailError(f"{provider} refused the sign-in ({resp.status_code}); connect the mailbox again")
    data = resp.json()
    return {
        "access": data["access_token"],
        "refresh": data.get("refresh_token"),
        "expires": time.time() + data.get("expires_in", 3600) - 60,
    }


async def complete(code: str, state: str, transport: httpx.AsyncBaseTransport | None = None) -> None:
    with session_scope() as s:
        pending, verifier = get_setting(s, "mail_oauth") or {}, get_secret(s, "mail_verifier") or ""
        client_id, secret = load_config(s).mail.client_id, get_secret(s, "mail_client_secret") or ""
        put_setting(s, "mail_oauth", {})  # single use
        put_secret(s, "mail_verifier", None)
    if not pending or not secrets.compare_digest(pending["state"], state) or pending["expires"] < time.time():
        raise MailError("the sign-in link expired; start again")
    tokens = await _token(
        pending["provider"],
        {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": pending["redirect"],
            "client_id": client_id,
            "client_secret": secret,
            "code_verifier": verifier,
        },
        transport,
    )
    with session_scope() as s:
        put_secret(s, "mail_tokens", json.dumps(tokens))


async def fetch_recent(days: int = 14, transport: httpx.AsyncBaseTransport | None = None) -> tuple[str, list[Mail]]:
    with session_scope() as s:
        mail, raw, secret = load_config(s).mail, get_secret(s, "mail_tokens"), get_secret(s, "mail_client_secret") or ""
    if mail.provider == "none" or not raw:
        return mail.provider, []
    tokens = json.loads(raw)
    if tokens["expires"] < time.time():
        if not tokens.get("refresh"):
            raise MailError("the mailbox connection expired; connect it again")
        fresh = await _token(
            mail.provider,
            {
                "grant_type": "refresh_token",
                "refresh_token": tokens["refresh"],
                "client_id": mail.client_id,
                "client_secret": secret,
                "scope": PROVIDERS[mail.provider]["scope"],
            },
            transport,
        )
        tokens = fresh | {"refresh": fresh["refresh"] or tokens["refresh"]}
        with session_scope() as s:
            put_secret(s, "mail_tokens", json.dumps(tokens))
    headers = {"Authorization": f"Bearer {tokens['access']}"}
    async with httpx.AsyncClient(timeout=30, headers=headers, transport=transport) as client:
        return mail.provider, await (_gmail if mail.provider == "gmail" else _outlook)(client, days)


async def _get(client: httpx.AsyncClient, url: str, params: Any) -> dict[str, Any]:
    resp = await client.get(url, params=params)
    if resp.status_code != 200:
        raise MailError(f"the mail API returned {resp.status_code}")
    return resp.json()


async def _gmail(client: httpx.AsyncClient, days: int) -> list[Mail]:
    base = "https://gmail.googleapis.com/gmail/v1/users/me/messages"
    listing = await _get(client, base, {"q": _QUERY.format(days=days), "maxResults": 100})
    out = []
    for ref in listing.get("messages", []):
        # Headers and snippet only. Bodies are never downloaded.
        msg = await _get(
            client,
            f"{base}/{ref['id']}",
            [("format", "metadata"), ("metadataHeaders", "From"), ("metadataHeaders", "Subject")],
        )
        head = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}
        out.append(
            Mail(
                msg["id"],
                head.get("from", ""),
                head.get("subject", ""),
                msg.get("snippet", ""),
                parse_when(int(msg.get("internalDate", 0))),
            )
        )
    return out


async def _outlook(client: httpx.AsyncClient, days: int) -> list[Mail]:
    since = (datetime.now(UTC) - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    data = await _get(
        client,
        "https://graph.microsoft.com/v1.0/me/messages",
        {
            "$select": "id,subject,from,receivedDateTime,bodyPreview",
            "$top": "100",
            "$filter": f"receivedDateTime ge {since}",
            "$orderby": "receivedDateTime desc",
        },
    )
    out = []
    for m in data.get("value", []):
        who = (m.get("from") or {}).get("emailAddress") or {}
        out.append(
            Mail(
                m["id"],
                f"{who.get('name', '')} <{who.get('address', '')}>",
                m.get("subject") or "",
                m.get("bodyPreview") or "",
                parse_when(m.get("receivedDateTime")),
            )
        )
    return out
