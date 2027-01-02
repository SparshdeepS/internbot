"""Drives one application from posting to outcome.

The runner never decides policy. It asks `hooks` whether it may continue and whether it may submit, and
it reports exactly what it observed. Anything short of visible confirmation is "unconfirmed".
"""

from __future__ import annotations

import asyncio
import re
import secrets
import string
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Literal, Protocol
from urllib.parse import urlsplit

from playwright.async_api import Browser, BrowserContext, Page, Request, Route
from playwright.async_api import Error as PlaywrightError

from internagent.answers.classify import classify
from internagent.answers.fields import Answer, FormField, Unresolved
from internagent.answers.resolver import Resolver
from internagent.automation.forms import FillError, FormDriver, PageState, Upload, page_state
from internagent.automation.platforms import Platform, locate, platform_for, says
from internagent.profile.schema import ProfileData
from internagent.security.urls import UnsafeURL, assert_safe_url

Mode = Literal["prepare", "submit", "assist"]
MAX_PAGES, MAX_ROUNDS = 15, 6
CONFIRM_SECONDS = 25
_NOT_SUBMISSIONS = re.compile(
    r"captcha|google-analytics|googletagmanager|doubleclick|segment\.|sentry|datadog|hotjar|cookielaw|onetrust|facebook|linkedin|bugsnag|amplitude|mixpanel|newrelic|nr-data",
    re.I,
)

_SENDS = re.compile(r"\b(?:submit|send|apply|finish)\b", re.I)
_REGISTER = says(r".*(?:create (?:an )?account|sign up|register).*", "button, a")


class Stopped(Exception):
    """The applicant paused or stopped the agent."""


class SubmitBlocked(Exception):
    """A safety rule forbids pressing submit. Carries a readable reason."""


class Hooks(Protocol):
    def check_alive(self) -> None: ...
    def authorize_submit(self, url: str) -> None: ...
    def clear_submit_marker(self) -> None: ...
    def checkpoint(self, data: dict[str, Any]) -> None: ...
    def event(self, message: str, screenshot: bytes | None = None, level: str = "info") -> None: ...
    def get_account(self, host: str) -> dict[str, Any] | None: ...
    def save_account(self, host: str, username: str, password: str) -> None: ...
    def save_session(self, host: str, state: Any) -> None: ...


@dataclass
class Plan:
    url: str
    mode: Mode
    profile: ProfileData
    resolver: Resolver
    resume: Upload | None
    # Returns text, file and whether the applicant already approved this exact letter.
    cover_letter: Callable[[], Awaitable[tuple[str, Upload, bool]]] | None
    cover_letter_mode: str = "required"
    review_generated: bool = True
    allow_account_creation: bool = False
    assist_minutes: int = 20


@dataclass
class Outcome:
    kind: Literal["ready", "submitted", "unconfirmed", "review", "closed", "failed"]
    detail: str = ""
    answers: list[dict[str, Any]] = field(default_factory=list)
    items: list[dict[str, Any]] = field(default_factory=list)
    evidence: dict[str, Any] = field(default_factory=dict)
    screenshot: bytes | None = None


def review_item(reason: str, category: str, f: FormField | None = None, suggestion: Any = None) -> dict[str, Any]:
    return {
        "reason": reason,
        "category": category,
        "question": f.question if f else "",
        "kind": f.kind if f else "",
        "options": f.options[:60] if f else [],
        "required": f.required if f else True,
        "suggestion": suggestion,
    }


class Runner:
    def __init__(self, browser: Browser, plan: Plan, hooks: Hooks):
        self.browser, self.plan, self.hooks = browser, plan, hooks
        self.platform: Platform = platform_for(plan.url)
        self.answers: list[dict[str, Any]] = []
        self.items: list[dict[str, Any]] = []
        self.handled: set[tuple[str, str]] = set()
        self.expanded: set[str] = set()
        self._hosts: dict[str, bool] = {}
        self._writes: list[str] = []

    # -- browser plumbing --------------------------------------------------------------------------

    async def _guard(self, route: Route, request: Request) -> None:
        """Keep pages away from private networks, including this application's own API."""
        parts = urlsplit(request.url)
        if parts.scheme in ("data", "blob", "about"):
            await route.continue_()
            return
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._hosts:
            try:
                await assert_safe_url(request.url)
                self._hosts[origin] = True
            except UnsafeURL:
                self._hosts[origin] = False
        await (route.continue_() if self._hosts[origin] else route.abort("blockedbyclient"))

    def _watch(self, request: Request) -> None:
        if request.method in ("POST", "PUT", "PATCH") and not _NOT_SUBMISSIONS.search(request.url):
            self._writes.append(urlsplit(request.url).netloc)

    async def _shot(self, page: Page) -> bytes | None:
        try:
            return await page.screenshot(type="jpeg", quality=55, full_page=True, timeout=10000)
        except PlaywrightError:
            return None

    async def run(self) -> Outcome:
        host = urlsplit(self.plan.url).hostname or ""
        account = self.hooks.get_account(host)
        context: BrowserContext = await self.browser.new_context(
            storage_state=(account or {}).get("storage_state"),
            viewport={"width": 1280, "height": 900},
            accept_downloads=False,
            locale="en-US",
        )
        context.set_default_timeout(12000)
        try:
            await context.route("**/*", self._guard)
            context.on("request", self._watch)
            page = await context.new_page()
            page.on("dialog", lambda d: asyncio.ensure_future(d.dismiss()))
            try:
                outcome = await self._run(context, page)
            except SubmitBlocked as exc:
                outcome = Outcome("review", str(exc), items=[review_item(str(exc), "blocked")])
            except FillError as exc:
                outcome = Outcome("review", str(exc), items=[*self.items, review_item(str(exc), "form")])
            pages = context.pages
            if outcome.screenshot is None and pages:
                outcome.screenshot = await self._shot(pages[-1])
            outcome.answers = outcome.answers or self.answers
            if account or self.hooks.get_account(host):
                self.hooks.save_session(host, await context.storage_state())
            return outcome
        finally:
            await context.close()

    # -- flow --------------------------------------------------------------------------------------

    async def _run(self, context: BrowserContext, page: Page) -> Outcome:
        plan = self.plan
        try:
            await assert_safe_url(plan.url)
        except UnsafeURL as exc:
            return Outcome("failed", f"refused to open the application: {exc}")
        response = await page.goto(plan.url, wait_until="domcontentloaded", timeout=45000)
        if response and response.status in (404, 410):
            return Outcome("closed", "the application page no longer exists")
        if response and response.status >= 500:
            raise PlaywrightError(f"the site returned {response.status}")
        if response and response.status in (401, 403, 429):
            return self._review(f"the site refused automated access ({response.status})", "access")
        page = await self.platform.open_form(page)
        driver = FormDriver(page)
        state = await page_state(page)
        if state.captcha == "challenge" and plan.mode != "assist" and not await self.platform.has_form(page):
            return self._review("the site shows a CAPTCHA", "captcha")
        if self.platform.is_closed(state.body) and not await driver.extract():
            return Outcome("closed", "the posting says it is closed")
        self.hooks.event(f"Opened the {self.platform.name} form")

        if plan.mode == "assist":
            return await self._assist(page, driver, state)

        for number in range(1, MAX_PAGES + 1):
            self.hooks.check_alive()
            state = await page_state(page)
            # A robot check next to the form does not stop the filling. It is left alone, and so is the submit button.
            robot_check = state.captcha == "challenge"
            if robot_check and not await self.platform.has_form(page):
                return self._review("the site shows a CAPTCHA", "captcha")
            if state.otp:
                return self._review("the site asks for a one-time code", "mfa")
            if state.password:
                if blocked := await self._authenticate(page, driver):
                    return blocked
                continue
            if number == 1 and not await self._is_form(page, driver):
                return self._review("no application form was found on this page", "form")
            fields = await self._complete(page, driver)
            self.hooks.checkpoint({"page": number, "url": page.url.split("?")[0], "answered": len(self.answers)})
            blocking = [i for i in self.items if i["required"]]
            submit, forward = await self.platform.find_submit(page), await self.platform.find_next(page)
            if blocking:
                return Outcome(
                    "review",
                    "1 question needs you" if len(blocking) == 1 else f"{len(blocking)} questions need you",
                    items=self.items,
                )
            if not fields and not submit and not forward:
                return self._review("no application form was found on this page", "form")
            if robot_check:
                return self._review("filled in, but the site has a CAPTCHA that only you can do", "captcha")
            if submit is None and forward is not None:
                if problem := await self._advance(page, driver, forward, fields):
                    return self._review(problem, "form")
                continue
            if submit is None:
                return self._review("could not find the submit button", "form")
            if plan.mode == "prepare":
                return Outcome("ready", "filled and ready to submit", screenshot=await self._shot(page))
            return await self._submit(page, submit)
        return self._review(f"the form has more than {MAX_PAGES} pages", "form")

    async def _is_form(self, page: Page, driver: FormDriver) -> bool:
        """Typing into a job search box would look like progress, so there must be a way forward as well."""
        if await self.platform.has_form(page):
            return True
        ahead = await self.platform.find_submit(page) or await self.platform.find_next(page)
        return ahead is not None and bool(await driver.extract())

    def _review(self, reason: str, category: str) -> Outcome:
        return Outcome("review", reason, items=[*self.items, review_item(reason, category)])

    # -- filling -----------------------------------------------------------------------------------

    async def _expand_sections(self, page: Page, driver: FormDriver) -> None:
        wanted = {"experience": len(self.plan.profile.experience), "education": len(self.plan.profile.education)}
        for name, (section, add) in self.platform.repeat_sections.items():
            if name in self.expanded:
                continue
            box = driver.frame.locator(section).first
            if not await box.count() or not await box.is_visible():
                continue
            self.expanded.add(name)
            present = {f.section_index for f in await driver.extract() if name in f.section.lower()}
            for _ in range(min(wanted[name], 4) - len(present)):
                button = locate(box, add).last
                if not await button.count():
                    break
                await button.click()
                await page.wait_for_timeout(250)

    async def _complete(self, page: Page, driver: FormDriver) -> list[FormField]:
        """Answer every question, including ones that appear because of earlier answers."""
        self.items = []
        fields: list[FormField] = []
        filled = False
        for _ in range(MAX_ROUNDS):
            fields = await driver.extract()
            await self._expand_sections(page, driver)
            fields = await driver.extract()
            fresh = [f for f in fields if (f.key, f.question) not in self.handled]
            if not fresh:
                break
            filled = True
            # Uploads first: many portals parse the résumé and overwrite fields that were already typed.
            for f in sorted(fresh, key=lambda f: f.kind != "file"):
                self.hooks.check_alive()
                self.handled.add((f.key, f.question))
                uploaded = await self._answer(driver, f)
                if uploaded:
                    await self.platform._settle(page)
                    await page.wait_for_timeout(300)
            await page.wait_for_timeout(200)
        if self.plan.mode == "assist" and not filled:
            return fields  # the applicant may be editing: never put back what they just cleared
        missing = {(i["question"]) for i in self.items}
        for f in await driver.unfilled(fields):
            if f.question in missing:
                continue
            record = next((a for a in reversed(self.answers) if a["key"] == f.key), None)
            if record and record["value"] not in (None, "", []) and f.kind != "file":
                await driver.fill(f, record["value"])  # the page reset it; try once more
                if f.key in {x.key for x in await driver.unfilled([f])}:
                    self.items.append(review_item("the page did not keep the answer", "form", f, record["value"]))
            elif f.kind != "file":
                self.items.append(review_item("required, but no answer is available", "unknown", f))
        return fields

    async def _answer(self, driver: FormDriver, f: FormField) -> bool:
        if f.kind == "password":
            return False
        intent = classify(f.question) if f.kind in ("file", "textarea") else None
        result: Answer | Unresolved
        value: Any
        if f.kind == "file" and intent == "resume":
            if self.plan.resume is None:
                self.items.append(review_item("upload a résumé first", "document", f))
                return False
            await driver.fill(f, self.plan.resume)
            self._record(f, self.plan.resume.filename, "document", "selected résumé")
            return True
        if intent == "cover_letter":
            mode = self.plan.cover_letter_mode
            if mode == "always" or (mode == "required" and f.required):
                if self.plan.cover_letter is None:
                    self.items.append(review_item("a cover letter is required", "document", f))
                    return False
                text, upload, approved = await self.plan.cover_letter()
                value = upload if f.kind == "file" else text
                if self.plan.review_generated and not approved:
                    self.items.append(
                        review_item("check the generated cover letter", "generated", f, text) | {"required": True}
                    )
                await driver.fill(f, value)
                self._record(f, upload.filename if f.kind == "file" else text, "ai", "cover letter")
                return f.kind == "file"
            if not f.required:
                self._record(f, None, "blank", "cover letters are off")
                return False
        await driver.load_options(f)
        result = await self.plan.resolver.resolve(f)
        if isinstance(result, Unresolved):
            self.items.append(review_item(result.reason, result.category, f, result.suggestion))
            return False
        if result.value is not None:
            try:
                await driver.fill(f, result.value)
            except FillError as exc:
                if not f.required:
                    self._record(f, None, "blank", str(exc))
                    return False
                self.items.append(review_item(str(exc), "form", f, result.value))
                return False
        if result.source in ("ai", "ai_fallback") and self.plan.review_generated:  # options a model chose count too
            self.items.append(
                review_item("check this generated answer", "generated", f, result.value) | {"required": True}
            )
        self._record(f, result.value, result.source, result.detail, result.confidence)
        return False

    def _record(self, f: FormField, value: Any, source: str, detail: str, confidence: float = 1.0) -> None:
        self.answers.append(
            {
                "key": f.key,
                "question": f.question,
                "section": f"{f.section} {f.section_index + 1}" if f.section else "",
                "kind": f.kind,
                "value": value,
                "source": source,
                "detail": detail,
                "confidence": confidence,
            }
        )

    async def _advance(self, page: Page, driver: FormDriver, button: Any, fields: list[FormField]) -> str | None:
        label = " ".join((await button.inner_text()).split())
        if _SENDS.search(label):  # only `_submit` may send a form, after it was authorized
            return f"the button “{label[:60]}” could send the form"
        before = (page.url, [(f.key, f.question) for f in fields])
        await button.click()
        for _ in range(40):
            await page.wait_for_timeout(300)
            now = await driver.extract()
            if (page.url, [(f.key, f.question) for f in now]) != before and (now or page.url != before[0]):
                await self.platform._settle(page)
                return None
            state = await page_state(page)
            if state.errors and state.invalid:
                return f"the form rejected an answer: {state.errors[0][:200]}"
        state = await page_state(page)
        return f"the form did not move to the next page{': ' + state.errors[0][:200] if state.errors else ''}"

    # -- accounts ----------------------------------------------------------------------------------

    async def _authenticate(self, page: Page, driver: FormDriver) -> Outcome | None:
        """Sign in, or create an account when the applicant allowed it. Returns an outcome only when blocked."""
        host = urlsplit(self.plan.url).hostname or ""
        if not self.platform.has_accounts:
            return self._review("the site asks for a sign-in", "account")
        account = self.hooks.get_account(host)
        tried = f"auth:{'signin' if account else 'create'}"
        if tried in self.expanded:
            return self._review("signing in did not work; check the account for this site", "account")
        self.expanded.add(tried)
        passwords = page.locator("input[type=password]:visible")
        if account is None:
            if not self.plan.allow_account_creation:
                return self._review("the site needs an account, and account creation is off", "account")
            if await passwords.count() < 2:
                link = page.locator("[data-automation-id=createAccountLink]").or_(locate(page, _REGISTER)).first
                if not await link.count():
                    return self._review("could not find how to create an account", "account")
                await link.click()
                await page.wait_for_timeout(600)
            email = self.plan.profile.personal.email
            alphabet = string.ascii_letters + string.digits
            password = "".join(secrets.choice(alphabet) for _ in range(18)) + "aZ7!"
            for box in await page.locator("input[type=checkbox]:visible").all():
                label = await box.evaluate(
                    "e => (e.labels?.[0]?.innerText || e.getAttribute('aria-label') || e.parentElement?.innerText || '').trim()"
                )
                answer = await self.plan.resolver.resolve(FormField("consent", label, "checkbox", True))
                if isinstance(answer, Unresolved):
                    return self._review(f"creating an account needs your consent: {label[:200]}", "account")
                await box.set_checked(bool(answer.value))
            # Saved before the click so a crash cannot orphan an account with an unknown password.
            self.hooks.save_account(host, email, password)
            self.hooks.event(f"Creating an account on {host}")
        else:
            email, password = account["username"], account["password"]
        await page.locator(
            "input[type=email]:visible, input[data-automation-id=email]:visible, input[autocomplete=username]:visible, input[name*=email i]:visible"
        ).first.fill(email)
        for i in range(await passwords.count()):
            await passwords.nth(i).fill(password)
        button = page.locator(
            "[data-automation-id=createAccountSubmitButton]:visible, [data-automation-id=signInSubmitButton]:visible, "
            "button[type=submit]:visible"
        ).first
        await button.click()
        await page.wait_for_timeout(800)
        await self.platform._settle(page)
        state = await page_state(page)
        if re.search(
            r"verify your (?:email|account)|(?:verification|confirmation) (?:email|link|code)|check your (?:email|inbox)",
            state.body,
            re.I,
        ):
            return self._review("the site sent a verification email; open it, then retry", "account")
        return None

    # -- submitting --------------------------------------------------------------------------------

    async def _submit(self, page: Page, button: Any) -> Outcome:
        state = await page_state(page)
        if state.captcha == "challenge":
            return self._review("the site shows a CAPTCHA", "captcha")
        before_url, before_body = page.url, state.body
        shot = await self._shot(page)
        self.hooks.check_alive()
        # Writes the durable marker. From here on a crash means "unconfirmed", never "retry".
        self.hooks.authorize_submit(page.url)
        self._writes.clear()
        try:
            await button.click()
        except PlaywrightError as exc:
            if not self._writes:
                self.hooks.clear_submit_marker()
                return self._review(f"the submit button could not be pressed: {str(exc).splitlines()[0][:160]}", "form")
        deadline = time.monotonic() + CONFIRM_SECONDS
        while time.monotonic() < deadline:
            await page.wait_for_timeout(400)
            state = await page_state(page)
            if evidence := self.platform.confirmation(page.url, state.body, before_url, before_body):
                return Outcome(
                    "submitted",
                    "the site confirmed the application",
                    screenshot=await self._shot(page),
                    evidence={"text": evidence[:400], "url": page.url.split("?")[0], "method": "page"},
                )
            # No request left the browser, so the form was certainly not sent.
            if not self._writes and (state.captcha == "challenge" or state.invalid or state.errors):
                self.hooks.clear_submit_marker()
                if state.captcha == "challenge":
                    return self._review("the site shows a CAPTCHA after pressing submit", "captcha")
                return self._review(
                    f"the form rejected an answer: {(state.errors or ['unknown field'])[0][:200]}", "form"
                )
        return Outcome(
            "unconfirmed",
            "submit was pressed, but the site showed no confirmation",
            screenshot=await self._shot(page) or shot,
            evidence={"url": page.url.split("?")[0], "requests_sent": len(self._writes), "errors": state.errors[:3]},
        )

    async def _assist(self, page: Page, driver: FormDriver, state: PageState) -> Outcome:
        """Visible window: the agent fills, the applicant solves CAPTCHAs and presses the buttons."""
        self.hooks.authorize_submit(page.url)
        before_url, before_body = page.url, state.body
        self.hooks.event("Waiting for you to check the form and submit it in the browser window")
        deadline = time.monotonic() + self.plan.assist_minutes * 60
        items: list[dict[str, Any]] = []
        seen_form = False
        self._writes.clear()
        while time.monotonic() < deadline:
            self.hooks.check_alive()
            if page.is_closed():
                break
            try:
                state = await page_state(page)
                if evidence := self.platform.confirmation(page.url, state.body, before_url, before_body):
                    return Outcome(
                        "submitted",
                        "you submitted it and the site confirmed",
                        screenshot=await self._shot(page),
                        evidence={"text": evidence[:400], "url": page.url.split("?")[0], "method": "assisted"},
                    )
                ready = await self.platform.has_form(page)
                if not ready and not seen_form and not state.password and state.captcha != "challenge":
                    # The applicant got past a sign-in or a robot check: carry on towards the form.
                    page = await self.platform.open_form(page, wait=1)
                    driver = FormDriver(page)
                    ready = await self.platform.has_form(page)
                elif (newest := page.context.pages[-1]) is not page and await self.platform.has_form(newest):
                    page, driver, ready = newest, FormDriver(newest), True
                seen_form |= ready
                if not state.password and (ready or seen_form):
                    await self._complete(page, driver)
                    items = self.items or items
                    before_body = before_body if page.url == before_url else ""
            except FillError as exc:
                self.hooks.event(str(exc), level="warning")
            except PlaywrightError:
                if page.is_closed():
                    break
            await asyncio.sleep(1)
        if not self._writes:
            self.hooks.clear_submit_marker()
            return Outcome(
                "review",
                "the window closed before anything was submitted",
                items=items or [review_item("not submitted yet", "assist")],
            )
        return Outcome(
            "unconfirmed",
            "no confirmation page was seen; tell the agent whether you submitted it",
            evidence={"requests_sent": len(self._writes)},
        )
