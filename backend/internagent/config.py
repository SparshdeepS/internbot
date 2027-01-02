"""Runtime configuration edited from the dashboard. Defaults are deliberately conservative."""

from __future__ import annotations

import enum
from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator, model_validator
from sqlalchemy.orm import Session

from internagent.db.models import Secret, Setting
from internagent.settings import get_settings


class Mode(enum.StrEnum):
    DISCOVERY = "discovery"
    PREPARE = "prepare"
    AUTONOMOUS = "autonomous"


class AgentState(enum.StrEnum):
    RUNNING = "running"
    PAUSED = "paused"
    STOPPED = "stopped"


class Matching(BaseModel):
    auto_apply_threshold: int = Field(80, ge=0, le=100)
    review_threshold: int = Field(55, ge=0, le=100)
    max_age_days: int = Field(60, ge=1, le=365)
    min_ai_confidence: float = Field(0.6, ge=0, le=1)

    @model_validator(mode="after")
    def _ordered(self) -> Matching:
        if self.review_threshold > self.auto_apply_threshold:
            raise ValueError("review_threshold must not exceed auto_apply_threshold")
        return self


class Discovery(BaseModel):
    interval_minutes: int = Field(60, ge=5, le=10080)
    respect_robots: bool = True
    title_keywords: list[str] = Field(default_factory=lambda: ["intern", "internship", "co-op", "coop"])
    max_new_per_run: int = Field(500, ge=1, le=20000)
    # Employers are learned from public community lists, then each employer's own board is read directly.
    find_employers: bool = True
    internship_lists: list[str] = Field(default_factory=lambda: ["SimplifyJobs/Summer2027-Internships"])
    employer_lists: list[str] = Field(default_factory=lambda: ["SimplifyJobs/New-Grad-Positions"])  # names only
    employer_interval_hours: int = Field(24, ge=6, le=720)


class Submission(BaseModel):
    # Off: the agent never presses submit on a real site, whatever the mode. Separate from the mode on purpose.
    auto_submit: bool = False
    daily_limit: int = Field(10, ge=0, le=200)
    concurrency: int = Field(1, ge=1, le=5)
    min_seconds_between: int = Field(60, ge=0, le=86400)
    allow_account_creation: bool = False
    tailor_resume: bool = False
    # Model-written prose waits for approval. Grounding checks catch invented facts, not loose phrasing.
    review_generated_text: bool = True
    cover_letter: Literal["never", "required", "always"] = "required"
    headless: bool = True
    assist_timeout_minutes: int = Field(20, ge=1, le=120)


class PlatformPolicy(BaseModel):
    """`auto` means the applicant checked that the platform permits automated submission."""

    submit: Literal["auto", "review"] = "review"
    requests_per_minute: int = Field(20, ge=1, le=120)


class AIProvider(BaseModel):
    kind: Literal["ollama", "openai_compatible", "anthropic"]
    model: str = Field(min_length=1)
    base_url: str | None = None
    input_cost_per_mtok: float = Field(0, ge=0)
    output_cost_per_mtok: float = Field(0, ge=0)
    context_tokens: int = Field(8192, ge=2048)
    timeout_seconds: int = Field(600, ge=5, le=1800)

    @field_validator("base_url")
    @classmethod
    def _http(cls, v: str | None) -> str | None:
        if v and not v.startswith(("http://", "https://")):
            raise ValueError("base_url must start with http:// or https://")
        return v.rstrip("/") if v else None


class AI(BaseModel):
    primary: AIProvider = Field(
        default_factory=lambda: AIProvider(
            kind="ollama", model=get_settings().default_ai_model, base_url=get_settings().default_ai_url
        )
    )
    fallback: AIProvider | None = None
    monthly_budget_usd: float = Field(5.0, ge=0)
    max_retries: int = Field(2, ge=0, le=5)


class Mail(BaseModel):
    provider: Literal["none", "gmail", "outlook"] = "none"
    client_id: str = ""
    sync_minutes: int = Field(30, ge=5, le=1440)


class Retention(BaseModel):
    events_days: int = Field(90, ge=1)
    screenshots_days: int = Field(30, ge=1)
    rejected_days: int = Field(120, ge=7)
    backup_keep: int = Field(7, ge=1, le=60)
    backup_hours: int = Field(24, ge=1)


class AppConfig(BaseModel):
    mode: Mode = Mode.PREPARE
    agent_state: AgentState = AgentState.PAUSED
    matching: Matching = Field(default_factory=Matching)
    discovery: Discovery = Field(default_factory=Discovery)
    submission: Submission = Field(default_factory=Submission)
    platforms: dict[str, PlatformPolicy] = Field(default_factory=dict)
    ai: AI = Field(default_factory=AI)
    mail: Mail = Field(default_factory=Mail)
    retention: Retention = Field(default_factory=Retention)

    def platform(self, name: str) -> PlatformPolicy:
        return self.platforms.get(name) or PlatformPolicy()


def load_config(session: Session) -> AppConfig:
    row = session.get(Setting, "config")
    return AppConfig.model_validate(row.value) if row else AppConfig()


def save_config(session: Session, config: AppConfig) -> None:
    put_setting(session, "config", config.model_dump(mode="json"))


def put_setting(session: Session, key: str, value: Any) -> None:
    row = session.get(Setting, key)
    if row:
        row.value = value
    else:
        session.add(Setting(key=key, value=value))
    session.flush()


def get_setting(session: Session, key: str, default: Any = None) -> Any:
    row = session.get(Setting, key)
    return row.value if row else default


# Names of secrets the API may set. Values are write-only: the API reports presence, never content.
SECRET_NAMES = ("ai_primary_key", "ai_fallback_key", "mail_client_secret", "mail_tokens")


def get_secret(session: Session, name: str) -> str | None:
    row = session.get(Secret, name)
    return row.value if row else None


def put_secret(session: Session, name: str, value: str | None) -> None:
    row = session.get(Secret, name)
    if not value:
        if row:
            session.delete(row)
    elif row:
        row.value = value
    else:
        session.add(Secret(name=name, value=value))
    session.flush()
