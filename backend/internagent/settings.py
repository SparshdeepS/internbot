"""Process-level settings read from the environment.

Anything a user changes at runtime lives in `config.AppConfig` (database) instead.
"""

from __future__ import annotations

import os
import secrets
from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="INTERNAGENT_", env_file=".env", extra="ignore")

    data_dir: Path = Path("data")
    database_url: str | None = None
    host: str = "127.0.0.1"
    port: int = 8484
    allowed_hosts: str = "localhost,127.0.0.1,[::1]"
    admin_token: str | None = None
    secret_key: str | None = None
    allow_real_submissions: bool = False
    # Lets discovery and the browser reach loopback addresses. Only for the bundled mock portals.
    allow_local_portals: bool = False
    cookie_secure: bool = False
    log_level: str = "INFO"
    frontend_dist: Path | None = None
    # Chromium's own process sandbox. Turn off only where the container is the boundary (see SECURITY.md).
    browser_sandbox: bool = True
    # First-run defaults; changed later in the dashboard.
    default_ai_url: str = "http://localhost:11434"
    default_ai_model: str = "qwen3:4b"

    @property
    def db_url(self) -> str:
        return self.database_url or f"sqlite:///{(self.data_dir / 'internagent.db').resolve()}"

    @property
    def is_sqlite(self) -> bool:
        return self.db_url.startswith("sqlite")

    def ensure_data_dir(self) -> Path:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        if os.name == "posix":
            self.data_dir.chmod(0o700)
        return self.data_dir


def read_or_create_secret(path: Path, factory=lambda: secrets.token_urlsafe(32)) -> str:
    """Return the secret stored at `path`, creating it with owner-only permissions if missing."""
    try:
        return path.read_text().strip()
    except FileNotFoundError:
        pass
    value = factory()
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:  # another process won the race
        return path.read_text().strip()
    with os.fdopen(fd, "w") as fh:
        fh.write(value)
    return value


@lru_cache
def get_settings() -> Settings:
    return Settings()
