"""Guards for URLs that come from listings. Those are untrusted and must not reach private networks."""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit

import anyio

from internagent.settings import get_settings


class UnsafeURL(ValueError):
    pass


def is_loopback_host(host: str) -> bool:
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host.strip("[]")).is_loopback
    except ValueError:
        return False


def _check_parts(url: str) -> tuple[str, int]:
    parts = urlsplit(url)
    if parts.scheme not in ("http", "https") or not parts.hostname:
        raise UnsafeURL("only http(s) URLs are allowed")
    if parts.username or parts.password:
        raise UnsafeURL("URLs with embedded credentials are not allowed")
    return parts.hostname, parts.port or (443 if parts.scheme == "https" else 80)


def _check_addresses(host: str, port: int) -> None:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise UnsafeURL(f"cannot resolve {host}") from exc
    for info in infos:
        ip = ipaddress.ip_address(str(info[4][0]).split("%")[0])
        if not ip.is_global or ip.is_multicast:
            raise UnsafeURL(f"{host} resolves to a private address")


async def assert_safe_url(url: str) -> None:
    host, port = _check_parts(url)
    if is_loopback_host(host):
        if get_settings().allow_local_portals:
            return
        raise UnsafeURL("local addresses are blocked")
    await anyio.to_thread.run_sync(_check_addresses, host, port)
