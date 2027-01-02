"""What differs between application platforms. Form reading and filling is shared."""

from __future__ import annotations

import re
import time
from typing import ClassVar, NamedTuple
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Locator, Page

from internagent.automation.forms import FormDriver, page_state
from internagent.security.urls import is_loopback_host

_CLOSED = re.compile(
    r"(?:no longer (?:accepting|available|open|active)|(?:job|position|posting|role|page)\b.{0,30}\b(?:has been filled|is closed|has closed|"
    r"has expired|not found|does(?:n't| not) exist|couldn.t be found|is no longer)|applications? (?:are|is) (?:now )?closed)",
    re.I,
)
_CONFIRMED = re.compile(
    r"(?:thank(?:s| you) for (?:applying|your application|submitting|your interest in (?:joining|working))|"
    r"application (?:has been |was |is )?(?:successfully )?(?:submitted|received|sent|complete\b)|"
    r"(?:we(?:'ve| have)|we) received your application|successfully (?:applied|submitted)|your application is on its way)",
    re.I,
)


_DOWN = re.compile(r"/drs/outage|/maintenance-page", re.I)  # Workday's planned maintenance


class Labelled(NamedTuple):
    """Elements whose whole text matches. Playwright's :text-matches() finds only the innermost element, which misses
    every button that wraps its text in a <span>."""

    css: str
    text: re.Pattern[str]


Selector = str | Labelled


def says(pattern: str, css: str = "button, a, [role=button], input[type=submit], input[type=button]") -> Labelled:
    return Labelled(css, re.compile(rf"^\s*(?:{pattern})[\s»›>→]*$", re.I))


def locate(scope: Page | Frame | Locator, selector: Selector) -> Locator:
    if isinstance(selector, str):
        return scope.locator(selector)
    return scope.locator(selector.css).filter(has_text=selector.text)


_JOB = r"(?:this |the |your )?(?:job|position|role|opening|internship|opportunity)"
_APPLY = says(
    rf"(?:click here to )?apply(?: now| online| manually| here| today)?|(?:apply|application) (?:for|to) {_JOB}|start (?:your |my )?application|i.m interested",
    "a, button, [role=button], input[type=button], input[type=submit], div[onclick], span[onclick], ukg-button, [data-automation*=apply i]",
)
_SUBMIT = says(r"(?:submit|send)(?: my| your)?(?: application)?")
_FINISH = says(r"apply|complete application|finish", "button[type=submit]")
_NEXT = says(
    r"(?:save (?:and|&) )?(?:next|continue|proceed)(?: step)?|review",
    "button, [role=button], input[type=submit], input[type=button], a[role=button]",
)
_REFUSE = says(
    r"(?:reject|decline|refuse|deny)(?: all)?(?: optional| non-essential)?(?: cookies)?|(?:only |use )?(?:strictly )?(?:necessary|essential)(?: cookies)?(?: only)?",
    "button",
)
_NAME = re.compile(r"\b(?:first|last|full|legal|given|family|preferred)[ _-]?name\b|^name\b|\bphone\b", re.I)
# The same word on the button that sends a finished form. Pressing it is a submission, so it is never "opened".
_SENDS_JS = """e => { const f = e.closest('form'); return !!f && !!f.querySelector(
  'input[type=file],input[type=email],input[type=tel],input[type=password],textarea,input[name*=name i]') }"""


_WHICH_JS = "e => [e.tagName, e.id, e.getAttribute('href'), (e.innerText || e.value || '').trim()].join(' ')"


class SiteDown(RuntimeError):
    """Nothing is wrong with the application. Try again in a few hours."""


class Platform:
    name: ClassVar[str] = "generic"
    hosts: ClassVar[str] = r"(?!)"
    apply_buttons: ClassVar[tuple[Selector, ...]] = ()
    submit: ClassVar[tuple[Selector, ...]] = ()
    next: ClassVar[tuple[Selector, ...]] = ()
    confirmed_url: ClassVar[str] = r"/(?:confirmation|thanks|thank-you|thank_you|success|submitted|complete)\b"
    has_accounts: ClassVar[bool] = False
    # Repeated sections to open before filling: (section selector, add-button selector)
    repeat_sections: ClassVar[dict[str, tuple[str, Selector]]] = {}

    async def open_form(self, page: Page, wait: float = 15) -> Page:
        """Get from the posting to the form, which can take several clicks and a new tab. Returns the page it is on.

        Many career sites draw their buttons seconds after the page has loaded, so nothing is decided before `wait`.
        """
        context, pressed = page.context, set[str]()
        for _ in range(6):
            await self._settle(page)
            button, deadline = None, time.monotonic() + wait
            while time.monotonic() < deadline:
                if _DOWN.search(page.url):
                    raise SiteDown("the site is down for maintenance")
                # Some postings offer to compare a résumé with the job. That is not the form if there is an Apply button.
                if await self.has_form(page, upload=False):
                    return page
                state = await page_state(page)
                if state.password or state.otp or state.captcha == "challenge" or self.is_closed(state.body):
                    return page
                button = await self._apply_button(page, pressed)
                if button is not None:
                    break
                if await self.has_form(page):
                    return page
                await page.wait_for_timeout(400)
            if button is None:
                return page
            before = len(context.pages)
            if not await self._press(page, button):
                return page
            for _ in range(10):  # a new tab takes a moment to appear
                if len(context.pages) > before:
                    page = context.pages[-1]
                    break
                await page.wait_for_timeout(150)
        return page

    async def has_form(self, page: Page, *, upload: bool = True) -> bool:
        """An application asks for a name or a file. A search box or a newsletter field is not a form."""
        fields = await FormDriver(page).extract()
        return any(_NAME.search(f.question) or (upload and f.kind == "file") for f in fields)

    async def _apply_button(self, page: Page, pressed: set[str]) -> Locator | None:
        for frame in page.frames:
            for selector in (*self.apply_buttons, _APPLY):
                found = locate(frame, selector)
                try:
                    for i in range(min(await found.count(), 6)):
                        one = found.nth(i)
                        if not await one.is_visible() or not await one.is_enabled() or await one.evaluate(_SENDS_JS):
                            continue
                        label = f"{page.url.split('#')[0]} {await one.evaluate(_WHICH_JS)}"
                        if label not in pressed:
                            pressed.add(label)
                            return one
                except PlaywrightError:
                    continue
        return None

    async def _press(self, page: Page, button: Locator) -> bool:
        where = page.url
        try:
            await button.click(timeout=4000)
            return True
        except PlaywrightError:
            if page.url != where:  # it worked, and the button went away with the old page
                return True
        await self._decline_cookies(page)  # a banner often covers the button
        try:
            await button.click(timeout=4000)
            return True
        except PlaywrightError:
            pass
        try:
            await button.dispatch_event("click", timeout=3000)
            return True
        except PlaywrightError:
            return False

    async def _decline_cookies(self, page: Page) -> None:
        refuse = page.locator("#onetrust-reject-all-handler").or_(locate(page, _REFUSE)).first
        try:
            if await refuse.is_visible():
                await refuse.click(timeout=2000)
        except PlaywrightError:
            pass

    async def _settle(self, page: Page) -> None:
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=15000)
            await page.wait_for_load_state("networkidle", timeout=4000)
        except PlaywrightError:
            pass  # analytics beacons can keep the network busy forever

    async def _first(self, page: Page, selectors: tuple[Selector, ...]) -> Locator | None:
        for frame in page.frames:
            for selector in selectors:
                loc = locate(frame, selector)
                try:
                    for i in range(min(await loc.count(), 5)):
                        if await loc.nth(i).is_visible() and await loc.nth(i).is_enabled():
                            return loc.nth(i)
                except PlaywrightError:
                    continue
        return None

    async def find_submit(self, page: Page) -> Locator | None:
        return await self._first(page, (*self.submit, _SUBMIT, _FINISH))

    async def find_next(self, page: Page) -> Locator | None:
        return await self._first(page, (*self.next, _NEXT))

    def is_closed(self, body: str) -> bool:
        return bool(_CLOSED.search(body[:6000]))

    def confirmation(self, url: str, body: str, before_url: str, before_body: str) -> str | None:
        """Evidence of success, or None. Wording that was already on the page beforehand does not count."""
        m = _CONFIRMED.search(body)
        if m and not _CONFIRMED.search(before_body):
            start = max(0, m.start() - 60)
            return " ".join(body[start : m.end() + 160].split())
        if url != before_url and re.search(self.confirmed_url, urlsplit(url).path, re.I) and m:
            return " ".join(m[0].split())
        return None


class Greenhouse(Platform):
    name = "greenhouse"
    hosts = r"(?:^|\.)greenhouse\.io$"
    submit = ("#submit_app", ".application--submit button", says(r".*submit.*", "button[type=submit]"))


class Lever(Platform):
    name = "lever"
    hosts = r"^jobs(?:\.eu)?\.lever\.co$"
    apply_buttons = (says(r".*apply.*", "a.postings-btn"),)
    submit = ("#btn-submit",)
    confirmed_url = r"/thanks\b"


class Ashby(Platform):
    name = "ashby"
    hosts = r"^jobs\.ashbyhq\.com$"
    apply_buttons = (says(r".*apply.*", "a[href$='/application']"),)
    submit = (".ashby-application-form-submit-button",)


class SmartRecruiters(Platform):
    name = "smartrecruiters"
    hosts = r"(?:^|\.)smartrecruiters\.com$"
    apply_buttons = ("#st-apply",)
    submit = ("[data-test=footer-submit]",)
    next = ("[data-test=footer-next]",)


_WORKDAY_FOOTER = "[data-automation-id=pageFooterNextButton], [data-automation-id=bottom-navigation-next-button]"
_ADD = says(r"add(?: another)?", "button")


class Workday(Platform):
    name = "workday"
    hosts = r"\.myworkdayjobs\.com$"
    apply_buttons = (
        "[data-automation-id=applyManually]",
        "[data-automation-id=adventureButton]",
        "[data-automation-id=SignInWithEmailButton]",  # the form with the password is one step further
    )
    next = (
        # The last page uses the same button for "Submit".
        says(r"(?!.*submit).*", _WORKDAY_FOOTER),
    )
    submit = (says(r".*submit.*", _WORKDAY_FOOTER),)
    has_accounts = True
    repeat_sections = {
        "experience": (
            "[data-automation-id=workExperienceSection], [aria-labelledby=Work-Experience-section]",
            _ADD,
        ),
        "education": (
            "[data-automation-id=educationSection], [aria-labelledby=Education-section]",
            _ADD,
        ),
    }


class Generic(Platform):
    has_accounts = True


PLATFORMS: tuple[Platform, ...] = (Greenhouse(), Lever(), Ashby(), SmartRecruiters(), Workday())
GENERIC = Generic()


def platform_for(url: str) -> Platform:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if is_loopback_host(host):  # bundled mock portals: /<platform>/...
        first = parts.path.strip("/").split("/")[0]
        return next((p for p in PLATFORMS if p.name == first), GENERIC)
    return next((p for p in PLATFORMS if re.search(p.hosts, host)), GENERIC)
