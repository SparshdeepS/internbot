"""Encryption at rest for the profile, answers, documents, screenshots and credentials."""

from __future__ import annotations

import json
from functools import lru_cache
from typing import Any

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import LargeBinary
from sqlalchemy.types import TypeDecorator

from internagent.settings import get_settings, read_or_create_secret


class DecryptionError(RuntimeError):
    pass


@lru_cache
def _fernet() -> Fernet:
    settings = get_settings()
    key = settings.secret_key
    if not key:
        settings.ensure_data_dir()
        key = read_or_create_secret(settings.data_dir / "secret.key", lambda: Fernet.generate_key().decode())
    try:
        return Fernet(key.encode())
    except ValueError as exc:
        raise DecryptionError("INTERNAGENT_SECRET_KEY is not valid; create one with: internagent new-key") from exc


def encrypt(data: bytes) -> bytes:
    return _fernet().encrypt(data)


def decrypt(token: bytes) -> bytes:
    try:
        return _fernet().decrypt(token)
    except InvalidToken as exc:
        raise DecryptionError("Cannot decrypt stored data: the secret key does not match this database") from exc


def reset_cache() -> None:
    _fernet.cache_clear()


class EncryptedText(TypeDecorator[str]):
    impl = LargeBinary
    cache_ok = True

    def process_bind_param(self, value: str | None, dialect: Any) -> bytes | None:
        return None if value is None else encrypt(value.encode())

    def process_result_value(self, value: bytes | None, dialect: Any) -> str | None:
        return None if value is None else decrypt(bytes(value)).decode()


class EncryptedJSON(TypeDecorator[Any]):
    impl = LargeBinary
    cache_ok = True

    def process_bind_param(self, value: Any, dialect: Any) -> bytes | None:
        return None if value is None else encrypt(json.dumps(value, default=str).encode())

    def process_result_value(self, value: bytes | None, dialect: Any) -> Any:
        return None if value is None else json.loads(decrypt(bytes(value)))
