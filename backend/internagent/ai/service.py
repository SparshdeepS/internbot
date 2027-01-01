"""Validated, cached, budgeted access to the configured models."""

from __future__ import annotations

import asyncio
import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Generic, TypeVar

from pydantic import BaseModel, ValidationError
from sqlalchemy import func, select

from internagent.ai.providers import Provider, ProviderError, build_provider, cost_usd, loads_object
from internagent.config import get_secret, load_config
from internagent.db.models import AICache, AIUsage
from internagent.db.session import session_scope

T = TypeVar("T", bound=BaseModel)


class AIUnavailable(RuntimeError):
    """No configured model could be reached. Retry later."""


class AIInvalid(RuntimeError):
    """Models answered but never produced output that passed validation."""


@dataclass
class AIResult(Generic[T]):  # noqa: UP046 - generic syntax needs Python 3.12
    value: T
    model: str
    used_fallback: bool = False
    cached: bool = False


class AIService:
    def __init__(self, providers: list[Provider] | None = None):
        self._override = providers
        # Local inference servers serialise requests anyway; queueing here keeps timeouts meaningful.
        self._lock = asyncio.Lock()

    def _providers(self) -> tuple[list[Provider], int, float]:
        with session_scope() as s:
            cfg = load_config(s).ai
            if self._override is not None:
                return self._override, cfg.max_retries, cfg.monthly_budget_usd
            configs = [(cfg.primary, get_secret(s, "ai_primary_key"))]
            if cfg.fallback:
                configs.append((cfg.fallback, get_secret(s, "ai_fallback_key")))
        providers = []
        for provider_cfg, key in configs:
            try:
                providers.append(build_provider(provider_cfg, key))
            except ProviderError:
                continue
        return providers, cfg.max_retries, cfg.monthly_budget_usd

    @staticmethod
    def month_cost() -> float:
        start = datetime.now(UTC).replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        with session_scope() as s:
            return s.scalar(select(func.coalesce(func.sum(AIUsage.cost_usd), 0.0)).where(AIUsage.ts >= start)) or 0.0

    @staticmethod
    def _log(provider: Provider, task: str, outcome: str, tokens: tuple[int, int] = (0, 0), ms: int = 0) -> None:
        cost = 0.0 if outcome == "cached" else cost_usd(provider.config, *tokens)
        with session_scope() as s:
            s.add(
                AIUsage(
                    provider=provider.config.kind,
                    model=provider.config.model,
                    task=task,
                    outcome=outcome,
                    input_tokens=tokens[0],
                    output_tokens=tokens[1],
                    cost_usd=cost,
                    latency_ms=ms,
                )
            )

    async def run(
        self,
        task: str,
        system: str,
        user: str,
        output: type[T],
        *,
        check: Callable[[T], None] | None = None,
        accept: Callable[[T], bool] | None = None,
        cache_key: str | None = None,
        max_tokens: int = 2000,
    ) -> AIResult[T]:
        """Ask the primary model, then the fallback.

        `check` raises ValueError for output that must be corrected; its message is sent back to the model.
        `accept` returns False for valid but too-uncertain output, which escalates to the fallback.
        `cache_key` identifies the question independently of per-call random tags.
        """
        providers, retries, budget = self._providers()
        if not providers:
            raise AIUnavailable("no AI provider is configured")
        schema = output.model_json_schema()
        last_valid: AIResult[T] | None = None
        unreachable: str | None = None
        invalid = ""

        for index, provider in enumerate(providers):
            paid = cost_usd(provider.config, 1_000_000, 1_000_000) > 0
            if paid and self.month_cost() >= budget:
                unreachable = unreachable or "the monthly AI budget is used up"
                continue
            key = None
            if cache_key is not None:
                key = hashlib.sha256(
                    json.dumps([task, provider.config.model, system, cache_key, schema]).encode()
                ).hexdigest()
                with session_scope() as s:
                    hit = s.get(AICache, key)
                    cached = hit.response if hit else None
                if cached is not None:
                    value = output.model_validate(cached)
                    self._log(provider, task, "cached")
                    result = AIResult(value, provider.config.model, index > 0, True)
                    if accept is None or accept(value):
                        return result
                    last_valid = result
                    continue

            prompt = user
            for attempt in range(retries + 1):
                started = time.monotonic()
                try:
                    async with self._lock:
                        raw = await provider.complete(system, prompt, schema, max_tokens)
                except ProviderError as exc:
                    self._log(provider, task, "error", ms=int((time.monotonic() - started) * 1000))
                    unreachable = str(exc)
                    if not exc.retryable or attempt == retries:
                        break
                    await asyncio.sleep(min(2**attempt, 8))
                    continue
                tokens, ms = (raw.input_tokens, raw.output_tokens), int((time.monotonic() - started) * 1000)
                try:
                    value = output.model_validate(loads_object(raw.text))
                    if check:
                        check(value)
                except (ValueError, ValidationError) as exc:
                    self._log(provider, task, "invalid", tokens, ms)
                    invalid = str(exc)[:800]
                    prompt = f"{user}\n\nYour previous reply was rejected: {invalid}\nReply again with corrected JSON."
                    continue
                self._log(provider, task, "ok", tokens, ms)
                if key:
                    with session_scope() as s:
                        s.merge(AICache(key=key, task=task, response=value.model_dump(mode="json")))
                result = AIResult(value, provider.config.model, index > 0)
                if accept is None or accept(value):
                    return result
                last_valid = result
                break

        if last_valid:
            return last_valid
        if invalid:
            raise AIInvalid(f"{task}: {invalid}")
        raise AIUnavailable(unreachable or "no AI provider is available")
