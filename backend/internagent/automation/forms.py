"""Reads and fills forms through the DOM. Every write is read back and verified."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Locator, Page

from internagent.answers.fields import FormField, match_option

_HERE = Path(__file__).parent
EXTRACT_JS = (_HERE / "extract.js").read_text(encoding="utf-8")
STATE_JS = (_HERE / "page_state.js").read_text(encoding="utf-8")
ACTION_MS = 8000


class FillError(RuntimeError):
    pass


@dataclass
class Upload:
    filename: str
    mime: str
    data: bytes


@dataclass
class PageState:
    captcha: str  # none | passive | challenge
    body: str
    errors: list[str]
    invalid: int
    password: bool
    otp: bool


def _is_widget(frame: Frame) -> bool:
    """CAPTCHA and analytics frames hold no application questions."""
    if frame.parent_frame is None:
        return False
    parts = urlsplit(frame.url)
    return bool(re.search(r"captcha|challenges\.cloudflare|doubleclick|googletagmanager", parts.netloc + parts.path))


async def page_state(page: Page) -> PageState:
    """Merge the state of every frame: CAPTCHAs and forms often live in iframes."""
    merged: dict[str, Any] = {
        "captcha": "none",
        "body": "",
        "errors": [],
        "invalid": 0,
        "password": False,
        "otp": False,
    }
    rank = {"none": 0, "passive": 1, "challenge": 2}
    for frame in page.frames:
        if _is_widget(frame):
            continue
        try:
            s = await frame.evaluate(STATE_JS)
        except PlaywrightError:
            continue  # frame navigated away or is not scriptable
        merged["captcha"] = max(merged["captcha"], s["captcha"], key=lambda k: rank[k])
        merged["body"] += "\n" + s["body"]
        merged["errors"] += s["errors"]
        merged["invalid"] += s["invalid"]
        merged["password"] |= s["password"]
        merged["otp"] |= s["otp"]
    return PageState(**merged)


class FormDriver:
    def __init__(self, page: Page):
        self.page = page
        self.frame: Frame = page.main_frame
        self._option_keys: dict[str, list[str]] = {}

    async def extract(self) -> list[FormField]:
        best: tuple[int, Frame, list[dict[str, Any]]] = (-1, self.page.main_frame, [])
        for frame in self.page.frames:
            if _is_widget(frame):
                continue
            try:
                raw = await frame.evaluate(EXTRACT_JS)
            except PlaywrightError:
                continue
            if len(raw) > best[0]:
                best = (len(raw), frame, raw)
        _, self.frame, raw = best
        fields = []
        for item in raw:
            self._option_keys[item["key"]] = item.pop("option_keys")
            fields.append(FormField(**item))
        return fields

    def _loc(self, key: str) -> Locator:
        return self.frame.locator(f'[data-ia="{key}"]').first

    async def load_options(self, f: FormField) -> None:
        """Open a custom dropdown to read its choices. Search-only comboboxes legitimately stay empty."""
        if f.kind != "combobox" or f.options or f.value:
            return
        loc = self._loc(f.key)
        try:
            await loc.click(timeout=ACTION_MS)
            f.options = await self._visible_options(loc, wait=700)
            await loc.press("Escape")
        except PlaywrightError:
            f.options = []

    async def _visible_options(self, loc: Locator, wait: int = 2500) -> list[str]:
        scope = await self._listbox(loc)
        options = scope.locator("[role=option]:visible")
        try:
            await options.first.wait_for(state="visible", timeout=wait)
        except PlaywrightError:
            return []
        texts = [" ".join(t.split()) for t in await options.all_inner_texts()]
        return [t for t in texts if t and not re.match(r"(no (options|results)|loading|searching|type to)", t, re.I)]

    async def _listbox(self, loc: Locator) -> Locator:
        for attr in ("aria-controls", "aria-owns"):
            ref = await loc.get_attribute(attr)
            if ref and await self.frame.locator(f'[id="{ref}"]').count():
                return self.frame.locator(f'[id="{ref}"]')
        return self.frame.locator("body")

    async def fill(self, f: FormField, value: Any) -> None:
        if value is None:
            return
        try:
            await self._fill(f, value)
        except PlaywrightError as exc:
            raise FillError(f"could not fill '{f.question[:80]}': {str(exc).splitlines()[0]}") from exc

    async def _fill(self, f: FormField, value: Any) -> None:
        loc = self._loc(f.key)
        if f.kind == "file":
            if not isinstance(value, Upload):
                raise FillError(f"no document for '{f.question}'")
            await loc.set_input_files({"name": value.filename, "mimeType": value.mime, "buffer": value.data})
            return
        if f.kind == "checkbox":
            await self._check(loc, bool(value))
        elif f.kind in ("radio", "button_group", "checkbox_group"):
            wanted = value if isinstance(value, list) else [value]
            keys = self._option_keys.get(f.key, [])
            for v in wanted:
                if v not in f.options:
                    raise FillError(f"'{v}' is not an option for '{f.question[:80]}'")
                option = self._loc(keys[f.options.index(v)])
                if f.kind == "button_group":
                    await option.click(timeout=ACTION_MS)
                else:
                    await self._check(option, True)
        elif f.kind == "select":
            if value not in f.options:
                raise FillError(f"'{value}' is not an option for '{f.question[:80]}'")
            key = self._option_keys[f.key][f.options.index(value)]
            await loc.select_option(value=key, timeout=ACTION_MS, force=not await loc.is_visible())
        elif f.kind == "combobox":
            await self._pick(loc, f, str(value))
        elif f.name == "location" and await loc.get_attribute("id") == "location-input":
            await self._lever_location(loc, f, str(value))
        else:
            await loc.fill(str(value), timeout=ACTION_MS)
            got = await loc.input_value()
            if (
                _digits(got) != _digits(str(value))
                if f.kind in ("tel", "number")
                else got.strip() != str(value).replace("\r", "").strip()
            ):
                # Masked inputs reject programmatic values; type like a keyboard would.
                await loc.fill("")
                await loc.press_sequentially(str(value), delay=15)
                got = await loc.input_value()
                if not got.strip():
                    raise FillError(f"'{f.question[:80]}' did not accept the value")

    async def _check(self, loc: Locator, want: bool) -> None:
        if await loc.is_checked() == want:
            return
        if await loc.is_visible():
            await loc.set_checked(want, timeout=ACTION_MS)
        else:
            await loc.evaluate("e => (e.labels && e.labels[0] ? e.labels[0] : e).click()")
        if await loc.is_checked() != want:
            raise FillError("a checkbox did not change state")

    async def _pick(self, loc: Locator, f: FormField, value: str) -> None:
        editable = await loc.evaluate("e => e.tagName === 'INPUT'")
        await loc.click(timeout=ACTION_MS)
        scope = await self._listbox(loc)
        choices = await self._visible_options(loc, wait=800 if editable and not f.options else 2500)
        target = value if value in choices else None
        if target is None and editable:
            # Progressively shorter queries: "Austin, Texas, United States" then "Austin, Texas" then "Austin".
            parts = value.split(",")
            for n in range(len(parts), 0, -1):
                query = ",".join(parts[:n]).strip()
                await loc.fill(query)
                choices = await self._visible_options(loc)
                target = match_option(value, choices) or match_option(query, choices) or _place_match(value, choices)
                if target:
                    break
        elif target is None:
            target = match_option(value, choices)
        if target is None:
            await loc.press("Escape")
            raise FillError(f"'{f.question[:80]}' has no option matching the answer")
        scope = await self._listbox(loc)
        index = [" ".join(t.split()) for t in await scope.locator("[role=option]:visible").all_inner_texts()].index(
            target
        )
        await scope.locator("[role=option]:visible").nth(index).click(timeout=ACTION_MS)

    async def _lever_location(self, loc: Locator, f: FormField, value: str) -> None:
        """Lever only stores a location picked from its suggestions; typed text alone is discarded."""
        suggestions = self.frame.locator(".dropdown-results .dropdown-location:visible")
        for query in (value, value.split(",")[0]):
            await loc.fill("")
            await loc.press_sequentially(query, delay=20)
            try:
                await suggestions.first.wait_for(state="visible", timeout=3500)
            except PlaywrightError:
                continue
            texts = [" ".join(t.split()) for t in await suggestions.all_inner_texts()]
            if target := match_option(value, texts) or _place_match(value, texts):
                await suggestions.nth(texts.index(target)).click()
                return
        raise FillError(f"'{f.question[:80]}' suggested no matching place")

    async def unfilled(self, fields: list[FormField]) -> list[FormField]:
        """Required fields that are still empty according to the page itself."""
        now = {f.key: f for f in await self.extract()}
        return [
            now[f.key]
            for f in fields
            if f.key in now
            and now[f.key].required
            and now[f.key].value in (None, "", [], False)
            and f.kind != "button_group"
        ]


def _digits(text: str) -> str:
    return re.sub(r"\D", "", text)[-10:]


def _place_match(value: str, options: list[str]) -> str | None:
    """'Austin, Texas, United States' vs 'Austin, TX, USA': the city must lead, and the hit must be unique or state-matched."""
    from internagent.matching.rules import country_code

    parts = [p.strip().lower() for p in value.split(",")]
    hits = [o for o in options if o.lower().split(",")[0].strip() == parts[0]]
    if len(hits) > 1 and len(parts) > 1:
        narrowed = [
            o
            for o in hits
            if any(p.strip().lower() in (parts[1], _STATE_CODES.get(parts[1], "")) for p in o.split(","))
        ]
        hits = narrowed or [o for o in hits if country_code(o) and country_code(o) == country_code(value)]
    return hits[0] if len(hits) == 1 else None


_STATE_CODES = dict(
    pair.split(":")
    for pair in (
        "alabama:al|alaska:ak|arizona:az|arkansas:ar|california:ca|colorado:co|connecticut:ct|delaware:de|florida:fl|georgia:ga|hawaii:hi|"
        "idaho:id|illinois:il|indiana:in|iowa:ia|kansas:ks|kentucky:ky|louisiana:la|maine:me|maryland:md|massachusetts:ma|michigan:mi|"
        "minnesota:mn|mississippi:ms|missouri:mo|montana:mt|nebraska:ne|nevada:nv|new hampshire:nh|new jersey:nj|new mexico:nm|new york:ny|"
        "north carolina:nc|north dakota:nd|ohio:oh|oklahoma:ok|oregon:or|pennsylvania:pa|rhode island:ri|south carolina:sc|south dakota:sd|"
        "tennessee:tn|texas:tx|utah:ut|vermont:vt|virginia:va|washington:wa|west virginia:wv|wisconsin:wi|wyoming:wy"
    ).split("|")
)
