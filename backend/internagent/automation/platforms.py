"""What differs between application platforms. Form reading and filling is shared."""

from __future__ import annotations

import re
from typing import ClassVar
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Locator, Page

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


class Platform:
    name: ClassVar[str] = "generic"
    hosts: ClassVar[str] = r"(?!)"
    apply_buttons: ClassVar[tuple[str, ...]] = ()
    submit: ClassVar[tuple[str, ...]] = ()
    next: ClassVar[tuple[str, ...]] = ()
    confirmed_url: ClassVar[str] = r"/(?:confirmation|thanks|thank-you|thank_you|success|submitted|complete)\b"
    has_accounts: ClassVar[bool] = False
    # Repeated sections to open before filling: (section selector, add-button selector)
    repeat_sections: ClassVar[dict[str, tuple[str, str]]] = {}

    async def open_form(self, page: Page) -> None:
        """Get from the posting to the form. A page that already shows one is left alone."""
        await self._settle(page)
        for selector in self.apply_buttons:
            button = page.locator(selector).first
            try:
                if await button.is_visible():
                    await button.click(timeout=8000)
                    await self._settle(page)
            except PlaywrightError:
                continue

    async def _settle(self, page: Page) -> None:
        try:
            await page.wait_for_load_state("domcontentloaded", timeout=15000)
            await page.wait_for_load_state("networkidle", timeout=4000)
        except PlaywrightError:
            pass  # analytics beacons can keep the network busy forever

    async def _first(self, page: Page, selectors: tuple[str, ...]) -> Locator | None:
        for frame in page.frames:
            for selector in selectors:
                loc = frame.locator(selector)
                try:
                    for i in range(min(await loc.count(), 5)):
                        if await loc.nth(i).is_visible() and await loc.nth(i).is_enabled():
                            return loc.nth(i)
                except PlaywrightError:
                    continue
        return None

    async def find_submit(self, page: Page) -> Locator | None:
        return await self._first(
            page,
            self.submit
            + (
                "button:text-matches('^\\\\s*(submit|send)( my| your)?( application)?\\\\s*$', 'i')",
                "input[type=submit][value*='submit' i]",
                "button:text-matches('^\\\\s*(apply|complete application|finish)\\\\s*$', 'i')[type=submit]",
            ),
        )

    async def find_next(self, page: Page) -> Locator | None:
        return await self._first(
            page,
            self.next
            + (
                "button:text-matches('^\\\\s*(next|continue|save (and|&) continue|next step|review)\\\\s*$', 'i')",
                "input[type=submit][value*='next' i]",
                "input[type=submit][value*='continue' i]",
            ),
        )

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
    submit = ("#submit_app", ".application--submit button", "button[type=submit]:text-matches('submit', 'i')")


class Lever(Platform):
    name = "lever"
    hosts = r"^jobs(?:\.eu)?\.lever\.co$"
    apply_buttons = ("a.postings-btn:text-matches('apply', 'i')",)
    submit = ("#btn-submit",)
    confirmed_url = r"/thanks\b"


class Ashby(Platform):
    name = "ashby"
    hosts = r"^jobs\.ashbyhq\.com$"
    apply_buttons = ("a[href$='/application']:text-matches('apply', 'i')",)
    submit = (".ashby-application-form-submit-button",)


class SmartRecruiters(Platform):
    name = "smartrecruiters"
    hosts = r"(?:^|\.)smartrecruiters\.com$"
    apply_buttons = ("#st-apply", "a:text-matches(\"^\\\\s*(i'm interested|apply now|apply)\\\\s*$\", 'i')")
    submit = ("[data-test=footer-submit]",)
    next = ("[data-test=footer-next]",)


class Workday(Platform):
    name = "workday"
    hosts = r"\.myworkdayjobs\.com$"
    apply_buttons = ("[data-automation-id=adventureButton]", "[data-automation-id=applyManually]")
    next = (
        "[data-automation-id=pageFooterNextButton]:not(:text-matches('submit', 'i'))",
        "[data-automation-id=bottom-navigation-next-button]:not(:text-matches('submit', 'i'))",
    )
    submit = (
        "[data-automation-id=pageFooterNextButton]:text-matches('submit', 'i')",
        "[data-automation-id=bottom-navigation-next-button]:text-matches('submit', 'i')",
    )
    has_accounts = True
    repeat_sections = {
        "experience": (
            "[data-automation-id=workExperienceSection], [aria-labelledby=Work-Experience-section]",
            "button[data-automation-id=Add], button[data-automation-id=add-button], button:text-matches('^add( another)?$', 'i')",
        ),
        "education": (
            "[data-automation-id=educationSection], [aria-labelledby=Education-section]",
            "button[data-automation-id=Add], button[data-automation-id=add-button], button:text-matches('^add( another)?$', 'i')",
        ),
    }


class Generic(Platform):
    apply_buttons = (
        "a:text-matches('^\\\\s*(apply|apply now|apply for this (job|position)|start application)\\\\s*$', 'i')",
        "button:text-matches('^\\\\s*(apply|apply now|apply for this (job|position)|start application)\\\\s*$', 'i'):not([type=submit])",
    )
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
