"""Page shapes seen on real career sites that the mock portals do not have. Served from memory, no network."""

import httpx
import pytest

from internagent.automation.platforms import SiteDown, platform_for
from internagent.automation.runner import Runner
from internagent.config import Mode
from internagent.db.models import Application, Internship, Source, Status
from internagent.db.session import session_scope
from internagent.discovery.adapters import ADAPTERS
from internagent.discovery.http import FetchError, PoliteClient
from internagent.pipeline import control
from internagent.pipeline.worker import launch
from internagent.upgrade import upgrade
from tests.conftest import add_job, get_job, set_config
from tests.portal import chromium

FORM = "<form><label>First name <input name=first></label><label>Last name <input name=last></label><button>Submit</button></form>"
LATER = "<script>setTimeout(() => document.body.insertAdjacentHTML('beforeend', `{}`), {})</script>"
JOB = "https://careers.example.com/job/1"


def later(html: str, ms: int = 1200) -> str:
    return LATER.replace("{}", html, 1).replace("{}", str(ms), 1)


async def opened(pages: dict[str, str], url: str = JOB):
    """Follow the Apply buttons and return the final path and whether a form is there."""
    async with chromium() as browser:
        context = await browser.new_context()

        async def serve(route):
            path = route.request.url.split("example.com", 1)[-1]
            await route.fulfill(body=f"<body>{pages.get(path, '')}</body>", content_type="text/html; charset=utf-8")

        await context.route("**/*", serve)
        page = await context.new_page()
        await page.goto(url)
        platform = platform_for(url)
        page = await platform.open_form(page, wait=3)
        return page.url.split("example.com", 1)[-1], await platform.has_form(page)


@pytest.mark.parametrize(
    "button",
    [
        "<button onclick=\"location='/form'\"><span>Apply Now</span></button>",
        "<a href='/form'><b>Apply now »</b></a>",
        "<div onclick=\"location='/form'\">Apply for this Position</div>",
        "<button onclick=\"location='/form'\">Apply to job</button>",
        "<a href='/form' target=_blank>Apply</a>",
        "<form><input name=q placeholder='Search jobs'></form><a href='/form'>Apply Now</a>",
        "<label>See how well you match <input type=file></label><a href='/form'>Apply Now</a>",
        "<div style='position:fixed;inset:0;z-index:9'><button onclick='this.parentElement.remove()'><span>Reject all</span></button></div>"
        "<a href='/form'>Apply</a>",
    ],
)
async def test_apply_buttons_of_real_sites_lead_to_the_form(button):
    assert await opened({"/job/1": later(button), "/form": later(FORM)}) == ("/form", True)


async def test_several_steps_to_the_form():
    pages = {
        "/job/1": "<a href='#' onclick=\"this.insertAdjacentHTML('afterend','<a href=/start>Apply Manually</a>')\">Apply</a>",
        "/start": later("<button onclick=\"location='/form'\"><span>Start application</span></button>"),
        "/form": FORM,
    }
    assert await opened(pages) == ("/form", True)


async def test_the_button_that_sends_a_form_is_never_pressed_on_the_way():
    form = "<form action='/sent'><input type=email name=mail><textarea></textarea><button><span>Apply</span></button></form>"
    assert (await opened({"/job/1": form}))[0] == "/job/1"


async def test_maintenance_is_recognised():
    with pytest.raises(SiteDown):
        await opened({}, "https://acme.wd1.example.com/wday/drs/outage?t=acme")


async def test_workday_submit_is_not_taken_for_next():
    """The last page uses the button of the earlier pages, with the text in a span."""
    platform = platform_for("https://acme.wd1.myworkdayjobs.com/x")
    async with chromium() as browser:
        page = await browser.new_page()
        for label, submit in (("Save and Continue", False), ("Submit", True)):
            await page.set_content(f"<button data-automation-id=pageFooterNextButton><span>{label}</span></button>")
            assert (await platform.find_submit(page) is not None) is submit
            assert (await platform.find_next(page) is not None) is not submit
        runner = Runner.__new__(Runner)
        why = await runner._advance(page, None, page.locator("button"), [])
        assert why and "could send the form" in why


async def test_workday_maintenance_does_not_drop_the_employer(ready):
    from internagent.discovery.engine import run_source

    def reply(request):
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        return httpx.Response(200, text="<html>Workday is down</html>")

    with session_scope() as s:
        source = Source(platform="workday", token="acme/wd1/Jobs", options={}, found=True)
        s.add(source)
        s.flush()
        sid = source.id
    client = PoliteClient(httpx.MockTransport(reply), backoff=0)
    for _ in range(5):
        with pytest.raises(FetchError, match="maintenance") as e:
            await run_source(sid, client)
        assert e.value.retryable
    with session_scope() as s:
        assert s.get_one(Source, sid).enabled
    assert "workday" in ADAPTERS


class _Chromium:
    def __init__(self, works):
        self.works, self.tried = works, []

    async def launch(self, channel, **_):
        from playwright.async_api import Error

        self.tried.append(channel)
        if channel not in self.works:
            raise Error("Executable doesn't exist")
        return f"browser {channel}"


async def test_another_browser_is_used_when_the_first_fails_or_died():
    from types import SimpleNamespace

    from internagent.pipeline.stages import BrowserMissing

    edge = _Chromium({"msedge"})
    assert await launch(SimpleNamespace(chromium=edge), True) == ("browser msedge", "msedge")
    assert edge.tried == [None, "msedge"]
    both = _Chromium({None, "msedge"})
    assert (await launch(SimpleNamespace(chromium=both), True, {None}))[1] == "msedge"
    with pytest.raises(BrowserMissing, match="Install Google Chrome"):
        await launch(SimpleNamespace(chromium=_Chromium(set())), True)


@pytest.mark.parametrize("deaths", [1, 2])
async def test_a_browser_that_dies_is_replaced(portal, ready, deaths):
    """What the log showed: "Target page, context or browser has been closed" in the middle of a form."""
    from internagent.ai.service import AIService
    from internagent.pipeline.stages import Retry, Stages
    from tests.conftest import FakeProvider

    set_config(lambda c: setattr(c, "mode", Mode.PREPARE))
    job_id, started = add_job(portal.url), []
    async with chromium() as good:

        async def browser(_headless):
            started.append(1)
            if len(started) > deaths:
                return good
            dying = await good.browser_type.launch()

            class Dying:
                async def new_context(self, **kw):
                    context = await dying.new_context(**kw)
                    original = context.new_page

                    async def new_page():
                        page = await original()
                        page.on("load", lambda *_: __import__("asyncio").ensure_future(dying.close()))
                        return page

                    context.new_page = new_page
                    return context

            return Dying()

        stages = Stages(AIService([FakeProvider({"answer": None, "fact_ids": [], "confidence": 0})]), None, browser)
        if deaths == 1:
            await stages.do_apply(job_id)
            assert get_job(job_id)[1].answers
        else:
            with pytest.raises(Retry, match="the browser closed while"):
                await stages.do_apply(job_id)
    assert len(started) == 2 and portal.submissions == []


def test_upgrade_retries_only_what_failed_for_the_old_reasons(ready):
    def failed(key, reason, status="requires_review", sent=False):
        i = add_job("http://x", canonical_key=key, title_key=key, status=status, status_reason=reason)
        with session_scope() as s:
            s.add(Application(internship_id=i, checkpoint={}, submit_started_at=control.utcnow() if sent else None))
        return i

    form = failed("a", "no application form was found on this page")
    dead = failed("b", "Page.wait_for_timeout: Target page, context or browser has been closed", "failed")
    asks = failed("c", "2 questions need you")
    sent = failed("d", "could not find the submit button", sent=True)
    set_config(lambda c: setattr(c.ai.primary, "timeout_seconds", 180))
    upgrade()
    assert [get_job(i)[0].status for i in (form, dead, asks, sent)] == ["queued", "queued", *["requires_review"] * 2]
    with session_scope() as s:
        assert control.load_config(s).ai.primary.timeout_seconds == 600
        s.get_one(Internship, form).status = Status.FAILED
    upgrade()
    assert get_job(form)[0].status == "failed"
