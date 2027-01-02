"""Background worker: claims jobs, keeps leases alive, obeys pause and emergency stop."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import socket
import uuid
from collections.abc import Collection
from datetime import timedelta

from playwright.async_api import Browser, Playwright, async_playwright
from playwright.async_api import Error as PlaywrightError
from sqlalchemy import delete

from internagent.ai.service import AIService
from internagent.config import AgentState, load_config
from internagent.db.models import Job, Worker, utcnow
from internagent.db.session import session_scope
from internagent.discovery.http import PoliteClient
from internagent.events import record
from internagent.pipeline import control, queue
from internagent.pipeline.scheduler import tick
from internagent.pipeline.stages import BrowserMissing, Retry, Stages, has_display
from internagent.settings import get_settings

log = logging.getLogger("internagent.worker")
LANES: dict[str, tuple[str, ...]] = {
    "discover": ("discover", "find"),
    "evaluate": ("evaluate",),
    "apply": ("apply",),
    "assist": ("assist",),
    "misc": ("mail", "maintenance"),
}


NAMES = {None: "the built-in browser", "msedge": "Microsoft Edge", "chrome": "Google Chrome"}


async def launch(pw: Playwright, headless: bool, avoid: Collection[str | None] = ()) -> tuple[Browser, str | None]:
    """Start the bundled Chromium, or else Edge or Chrome. Browsers that closed by themselves before come last."""
    problem: PlaywrightError | None = None
    for channel in sorted(NAMES, key=lambda c: c in avoid):
        try:
            browser = await pw.chromium.launch(
                channel=channel,
                headless=headless,
                chromium_sandbox=get_settings().browser_sandbox,
                args=["--disable-gpu"] if headless else [],  # faulty graphics drivers can take the browser down
            )
            return browser, channel
        except PlaywrightError as exc:
            problem = problem or exc
            log.warning(
                "browser did not start", extra={"data": {"channel": channel or "bundled", "why": str(exc)[:500]}}
            )
    first = str(problem).strip().splitlines()[0][:160]
    raise BrowserMissing(
        f"no browser could be started on this computer. Install Google Chrome or Microsoft Edge, then try again ({first})"
    ) from problem


class WorkerPool:
    def __init__(
        self,
        ai: AIService | None = None,
        client: PoliteClient | None = None,
        *,
        tick_seconds: float = 5,
        poll_seconds: float = 0.5,
    ):
        self.id = f"{socket.gethostname()[:30]}-{os.getpid()}-{uuid.uuid4().hex[:6]}"
        self.client = client or PoliteClient()
        self.stages = Stages(ai or AIService(), self.client, self._browser)
        self.tick_seconds, self.poll_seconds = tick_seconds, poll_seconds
        self.running: dict[asyncio.Task[None], tuple[str, Job]] = {}
        self._pw: Playwright | None = None
        self._browsers: dict[bool, Browser] = {}
        self._launch = asyncio.Lock()
        self._unstable: set[str | None] = set()
        self._stop = asyncio.Event()

    async def _browser(self, headless: bool) -> Browser:
        async with self._launch:
            if self._pw is None:
                self._pw = await async_playwright().start()
            browser = self._browsers.get(headless)
            if browser is None or not browser.is_connected():
                browser, channel = await launch(self._pw, headless or not has_display(), self._unstable)
                self._browsers[headless] = browser
                if headless:  # a visible window is closed by the applicant
                    browser.on("disconnected", lambda _: self._lost(channel))
            return browser

    def _lost(self, channel: str | None) -> None:
        if self._stop.is_set():
            return
        self._unstable.add(channel)
        with session_scope() as s:
            record(s, "browser", f"{NAMES[channel]} closed by itself".capitalize(), level="warning")

    def shutdown(self) -> None:
        self._stop.set()

    async def run(self) -> None:
        with session_scope() as s:
            s.merge(Worker(id=self.id, started_at=utcnow(), heartbeat_at=utcnow(), current=[]))
        keepers = [
            asyncio.create_task(self._every(10, self._beat)),
            asyncio.create_task(self._every(self.tick_seconds, self._tick)),
            asyncio.create_task(self._every(0.5, self._watch_stop)),
        ]
        try:
            while not self._stop.is_set():
                if not self._claim_some():
                    with contextlib.suppress(TimeoutError):
                        await asyncio.wait_for(self._stop.wait(), self.poll_seconds)
                await asyncio.sleep(0)
        finally:
            await self._cancel_running(None)
            for k in keepers:
                k.cancel()
            await asyncio.gather(*keepers, return_exceptions=True)
            for b in self._browsers.values():
                with contextlib.suppress(Exception):
                    await b.close()
            if self._pw:
                await self._pw.stop()
            await self.client.aclose()
            with session_scope() as s:
                if row := s.get(Worker, self.id):
                    s.delete(row)

    async def _every(self, seconds: float, fn) -> None:
        while True:
            try:
                await fn()
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("periodic task failed")
            await asyncio.sleep(seconds)

    async def _beat(self) -> None:
        queue.heartbeat(self.id)
        with session_scope() as s:
            if row := s.get(Worker, self.id):
                row.heartbeat_at = utcnow()
                row.current = [{"kind": j.kind, **j.payload} for _, j in self.running.values()]

    async def _tick(self) -> None:
        queue.heartbeat(self.id)
        with session_scope() as s:
            s.execute(delete(Worker).where(Worker.heartbeat_at < utcnow() - timedelta(minutes=5), Worker.id != self.id))
        for job in queue.recover_expired(self.id):
            log.warning("recovered job from a lost worker", extra={"data": {"job": job.id, "kind": job.kind}})
        if fixed := control.reconcile():
            with session_scope() as s:
                record(s, "recovery", f"Recovered {fixed} interrupted item{'s' if fixed != 1 else ''}", level="warning")
        tick()

    async def _watch_stop(self) -> None:
        if any(lane != "misc" for lane, _ in self.running.values()) and control.agent_state() == AgentState.STOPPED:
            await self._cancel_running({"discover", "evaluate", "apply", "assist"})

    async def _cancel_running(self, lanes: set[str] | None) -> None:
        tasks = [t for t, (lane, _) in self.running.items() if lanes is None or lane in lanes]
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def _claim_some(self) -> bool:
        with session_scope() as s:
            config = load_config(s)
        active = config.agent_state == AgentState.RUNNING
        limits = {
            "discover": 12 if active else 0,  # mostly waiting: each site has its own rate limit
            "evaluate": 1 if active else 0,
            "apply": config.submission.concurrency if active else 0,
            "assist": 1 if config.agent_state != AgentState.STOPPED else 0,
            "misc": 1,
        }
        claimed = False
        for lane, kinds in LANES.items():
            busy = sum(1 for name, _ in self.running.values() if name == lane)
            while busy < limits[lane] and (job := queue.claim(self.id, list(kinds))):
                task = asyncio.create_task(self._execute(job))
                self.running[task] = (lane, job)
                task.add_done_callback(lambda t: self.running.pop(t, None))
                busy, claimed = busy + 1, True
        return claimed

    async def _execute(self, job: Job) -> None:
        try:
            await self.stages.run(job)
        except asyncio.CancelledError:
            queue.retry_later(job.id, "cancelled", count_attempt=False)
            if job.kind == "evaluate":
                control.reconcile()
            raise
        except control.Deferred as exc:
            queue.retry_later(
                job.id, str(exc), delay=max(exc.until - utcnow(), timedelta(seconds=1)), count_attempt=False
            )
        except Retry as exc:
            if not queue.retry_later(job.id, str(exc), delay=exc.delay, count_attempt=exc.counts):
                self.stages.exhausted(job, str(exc))
        except Exception as exc:
            log.exception("job failed", extra={"data": {"job": job.id, "kind": job.kind}})
            with session_scope() as s:
                record(
                    s,
                    "error",
                    f"A {job.kind} job failed: {type(exc).__name__}: {exc}"[:300],
                    level="error",
                    internship_id=job.payload.get("internship_id"),
                )
            if not queue.retry_later(job.id, f"{type(exc).__name__}: {exc}"):
                self.stages.exhausted(job, f"{type(exc).__name__}: {exc}"[:200])
        else:
            queue.finish(job.id)
