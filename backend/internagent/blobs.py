"""Encrypted binary storage inside the database, so backups and retention cover files too."""

from __future__ import annotations

import hashlib

from sqlalchemy.orm import Session

from internagent.db.models import Blob
from internagent.security.crypto import decrypt, encrypt


def put_blob(session: Session, data: bytes, mime: str) -> Blob:
    blob = Blob(sha256=hashlib.sha256(data).hexdigest(), mime=mime, data=encrypt(data))
    session.add(blob)
    session.flush()
    return blob


def get_blob(session: Session, blob_id: int) -> tuple[bytes, str]:
    blob = session.get(Blob, blob_id)
    if blob is None:
        raise LookupError(f"blob {blob_id} not found")
    return decrypt(blob.data), blob.mime
