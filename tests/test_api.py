from __future__ import annotations

import re
import time

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from internagent.api import security
from internagent.api.app import create_app
from internagent.config import AgentState, get_secret, load_config, put_secret
from internagent.db.models import Application, Event, Internship, Job, Source, Status
from internagent.db.session import session_scope
from internagent.events import transition
from internagent.pipeline import review
from tests.conftest import add_job, get_job, make_profile

TOKEN = "test-token-for-pytest-only"
H = {"X-Internagent": "1"}


@pytest.fixture
def anon():
    security._failures.clear()
    return TestClient(create_app(), base_url="http://localhost:8484", follow_redirects=False)


@pytest.fixture
def api(anon):
    anon.headers.update(H)
    assert anon.post("/api/login", json={"token": TOKEN}).status_code == 204
    return anon


# --- protection -----------------------------------------------------------------------------------


def test_every_route_needs_a_session(anon):
    """Walks the real route table, so a new endpoint cannot be forgotten."""
    from internagent.api.routes import router

    checked = 0
    for route in router.routes:
        path = re.sub(r"\{[^}]+\}", "1", route.path)
        if path in security.OPEN_PATHS:
            continue
        for method in route.methods - {"HEAD"}:
            assert anon.request(method, path, headers=H).status_code == 401, (method, path)
            checked += 1
    assert checked > 35


def test_login_cookie_flags_and_wrong_token(anon):
    assert anon.post("/api/login", json={"token": "nope"}, headers=H).status_code == 401
    r = anon.post("/api/login", json={"token": TOKEN}, headers=H)
    cookie = r.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=strict" in cookie and TOKEN not in cookie


def test_guessing_is_slowed_down(anon):
    for _ in range(10):
        anon.post("/api/login", json={"token": "x"}, headers=H)
    assert anon.post("/api/login", json={"token": TOKEN}, headers=H).status_code == 429


@pytest.mark.parametrize("cookie", ["", "a.b.c", "9999999999.1.x.deadbeef", "é", "nan.0.x." + "0" * 64])
def test_forged_cookies(anon, cookie):
    r = anon.get("/api/overview", headers={"cookie": f"{security.COOKIE}={cookie}".encode()})
    assert r.status_code == 401


def test_expired_session_and_logout_everywhere(api, monkeypatch):
    old = api.cookies[security.COOKIE]
    now = time.time()
    monkeypatch.setattr(security.time, "time", lambda: now + security.LIFETIME + 5)
    raw = {"cookie": f"{security.COOKIE}={old}"}
    assert api.get("/api/overview", headers=raw).status_code == 401
    monkeypatch.undo()
    api.cookies.clear()
    assert api.get("/api/overview", headers=raw).status_code == 200
    api.post("/api/logout", headers=raw)
    assert api.get("/api/overview", headers=raw).status_code == 401


def test_cross_site_requests_are_refused(api):
    del api.headers["X-Internagent"]
    assert api.post("/api/agent/stop").status_code == 403
    assert api.post("/api/agent/stop", headers=H | {"Origin": "https://evil.example"}).status_code == 403
    assert api.post("/api/agent/stop", headers=H | {"Origin": "http://localhost:8484"}).status_code == 204


def test_foreign_host_header_is_refused(api):
    assert api.get("/api/overview", headers={"host": "evil.example"}).status_code == 400  # DNS rebinding


def test_headers_and_size_limit(api):
    r = api.get("/api/overview")
    assert r.headers["cache-control"] == "no-store" and "frame-ancestors 'none'" in r.headers["content-security-policy"]
    assert api.put("/api/profile", content=b"x", headers={"content-length": "99999999"}).status_code == 413


def test_secrets_can_be_written_but_never_read(api):
    assert api.put("/api/secrets/ai_fallback_key", json={"value": "sk-very-secret"}).status_code == 204
    body = api.get("/api/config").text
    assert "sk-very-secret" not in body and api.get("/api/config").json()["secrets"]["ai_fallback_key"] is True
    with session_scope() as s:
        assert get_secret(s, "ai_fallback_key") == "sk-very-secret"
    assert api.put("/api/secrets/mail_tokens", json={"value": "x"}).status_code == 404
    api.put("/api/secrets/ai_fallback_key", json={"value": ""})
    assert api.get("/api/config").json()["secrets"]["ai_fallback_key"] is False


def test_sensitive_columns_are_encrypted_on_disk(api, env):
    api.put("/api/profile", json=make_profile().model_dump(mode="json"))
    api.post("/api/answers", json={"question": "What is your favourite editor?", "answer": "zanzibar-editor"})
    raw = b"".join(p.read_bytes() for p in (env / "data").glob("internagent.db*"))
    for secret in (b"jordan.rivera@example.edu", b"512 555 0142", b"zanzibar-editor", b"Rivera"):
        assert secret not in raw


# --- behaviour ------------------------------------------------------------------------------------


def test_agent_needs_a_profile_before_it_starts(api):
    r = api.post("/api/agent/start")
    assert r.status_code == 409 and "email" in r.json()["detail"]
    api.put("/api/profile", json=make_profile().model_dump(mode="json"))
    assert api.post("/api/agent/start").status_code == 204
    assert api.get("/api/overview").json()["agent_state"] == "running"


def test_saving_settings_cannot_restart_a_stopped_agent(api):
    api.put("/api/profile", json=make_profile().model_dump(mode="json"))
    api.post("/api/agent/start")
    stale = api.get("/api/config").json()["config"]
    api.post("/api/agent/stop")
    stale["submission"]["daily_limit"] = 3
    assert api.put("/api/config", json=stale).status_code == 204
    with session_scope() as s:
        c = load_config(s)
        assert c.agent_state == AgentState.STOPPED and c.submission.daily_limit == 3


def test_invalid_settings_are_rejected(api):
    cfg = api.get("/api/config").json()["config"]
    cfg["matching"] |= {"review_threshold": 90, "auto_apply_threshold": 50}
    assert api.put("/api/config", json=cfg).status_code == 422


def test_overview_counts_real_rows(api):
    a = add_job("http://127.0.0.1:1", status="applying", company="A Labs", canonical_key="a")
    add_job("http://127.0.0.1:1", status="requires_review", company="B Labs", canonical_key="b", ever_eligible=True)
    d = add_job("http://127.0.0.1:1", status="requires_review", company="D Labs", canonical_key="d")
    add_job("http://127.0.0.1:1", status="failed", company="C Labs", canonical_key="c")
    from internagent.db.models import Application, utcnow

    with session_scope() as s:
        s.add(Application(internship_id=a, checkpoint={}, submitted_at=utcnow(), submit_started_at=utcnow()))
        s.add(Application(internship_id=d, checkpoint={}, review_items=[]))
        job = s.get_one(Internship, a)
        for st in (Status.SUBMITTED, Status.INTERVIEW, Status.EMPLOYER_REJECTED):
            transition(s, job, st)
    o = api.get("/api/overview").json()
    assert o["totals"] == {
        "discovered": 4,
        "eligible": 1,
        "submitted": 1,
        "review": 1,
        "maybe": 1,
        "failed": 1,
        "interviews": 1,
        "offers": 0,
    }
    assert o["rates"] == {"submission": 50.0, "response": 100.0, "interview": 100.0, "offer": 0.0}
    assert o["activity"][-1]["discovered"] == 4 and o["activity"][-1]["submitted"] == 1
    assert [j["company"] for j in api.get("/api/review").json()] == ["D Labs"]
    assert [j["company"] for j in api.get("/api/review", params={"maybe": True}).json()] == ["B Labs"]


def test_search_filter_sort_and_paging(api):
    for n in range(5):
        add_job(
            "http://127.0.0.1:1", company=f"Firm{n} Labs", canonical_key=str(n), status="eligible", score=50 + n * 10
        )
    r = api.get("/api/internships", params={"min_score": 70, "sort": "score", "size": 2}).json()
    assert r["total"] == 3 and [j["score"] for j in r["items"]] == [90, 80]
    assert api.get("/api/internships", params={"q": "firm3 austin"}).json()["total"] == 1
    assert api.get("/api/internships", params={"q": "%"}).json()["total"] == 0  # wildcard is literal
    assert api.get("/api/internships", params={"status": "submitted"}).json()["total"] == 0


def test_bad_actions_explain_themselves(api):
    job = add_job("http://127.0.0.1:1", status="submitted")
    for action in ("approve", "reject", "assist", "drop table"):
        r = api.post(f"/api/internships/{job}/actions", json={"action": action})
        assert r.status_code == 409 and r.json()["detail"]
    assert get_job(job)[0].status == "submitted"


def test_answers_must_match_the_options(api):
    from internagent.answers.fields import FormField
    from internagent.automation.runner import review_item
    from internagent.db.models import Application

    job = add_job("http://127.0.0.1:1", status="requires_review")
    item = review_item("no policy", "unknown", FormField("k", "Shirt size?", "select", True, ["S", "M"]))
    with session_scope() as s:
        s.add(Application(internship_id=job, checkpoint={}, review_items=[item]))
    send = lambda a: api.post(f"/api/internships/{job}/answers", json={"answers": a})  # noqa: E731
    assert send([{"question": "Shirt size?", "value": "XL"}]).status_code == 409
    assert send([]).status_code == 409
    assert send([{"question": "Other?", "value": "S"}]).status_code == 409
    assert api.get("/api/answers").json() == []  # a refused request stores nothing
    assert send([{"question": "Shirt size?", "value": "M", "scope": "always"}]).status_code == 204
    assert get_job(job)[0].status == "queued" and api.get("/api/answers").json()[0]["answer"] == "M"


def test_sources(api):
    r = api.post("/api/sources", json={"url": "https://boards.greenhouse.io/stripe", "watchlisted": True})
    assert r.status_code == 201 and r.json()["platform"] == "greenhouse"
    assert api.post("/api/sources", json={"url": "https://job-boards.greenhouse.io/stripe"}).status_code == 409
    assert api.post("/api/sources", json={"url": "http://169.254.169.254/latest"}).status_code == 422
    sid = r.json()["id"]
    assert api.post(f"/api/sources/{sid}/run").status_code == 409  # agent is paused
    assert api.patch(f"/api/sources/{sid}", json={"enabled": False, "interval_minutes": 30}).status_code == 204
    assert api.get("/api/sources").json()[0]["interval_minutes"] == 30
    assert api.delete(f"/api/sources/{sid}").status_code == 204
    with session_scope() as s:
        assert s.scalar(select(Source)) is None


def test_uploads_must_be_readable_pdfs(api):
    send = lambda data: api.post("/api/resumes", files={"file": ("../../x.pdf", data)}, data={"name": "Main"})  # noqa: E731
    assert send(b"<html>").status_code == 422
    assert send(b"%PDF-1.4 broken").status_code == 422


def test_screenshots_cannot_be_used_to_read_other_files(api):
    from internagent.blobs import put_blob

    with session_scope() as s:
        secret = put_blob(s, b"%PDF-private", "application/pdf").id
        shot = put_blob(s, b"jpeg", "image/jpeg").id
        s.add(Event(kind="browser", message="x", screenshot_id=shot))
    assert api.get(f"/api/screenshots/{secret}").status_code == 404
    assert api.get(f"/api/screenshots/{shot}").content == b"jpeg"


def test_events_after_cursor(api):
    with session_scope() as s:
        for n in range(3):
            s.add(Event(kind="x", message=f"m{n}"))
    first = api.get("/api/events").json()
    assert [e["message"] for e in first][:3] == ["m2", "m1", "m0"]
    assert api.get("/api/events", params={"after": first[0]["id"]}).json() == []


def test_mail_callback_rejects_unknown_state(api):
    assert (
        api.get("/api/mail/callback", params={"code": "x", "state": "forged"})
        .headers["location"]
        .endswith("mail=failed")
    )
    with session_scope() as s:
        put_secret(s, "mail_verifier", None)
        assert get_secret(s, "mail_tokens") is None


def test_changing_limits_wakes_deferred_applications(api):
    from datetime import timedelta

    from internagent.db.models import utcnow
    from internagent.pipeline.queue import enqueue

    with session_scope() as s:
        enqueue(s, "apply", {"internship_id": 1}, run_at=utcnow() + timedelta(hours=9))
    api.put("/api/config", json=api.get("/api/config").json()["config"])
    with session_scope() as s:
        assert s.scalar(select(Job.run_at)) <= utcnow()


def test_found_employers(api):
    with session_scope() as s:
        s.add_all(
            [Source(platform="lever", token=t, company=t.title(), found=True, options={}) for t in ("acme", "zeta")]
        )
    assert api.get("/api/sources").json() == [], "thousands of found boards do not crowd the applicant's list"
    got = api.get("/api/employers").json()
    assert (got["enabled"], got["total"], got["checked"]) == (True, 2, 0)
    [zeta] = api.get("/api/employers", params={"q": "ZET"}).json()["items"]
    assert api.delete(f"/api/sources/{zeta['id']}").status_code == 204
    got = api.get("/api/employers").json()
    assert (got["total"], got["active"]) == (2, 1), "removed ones are remembered, so they are not found again"
    assert api.post("/api/sources", json={"url": "https://jobs.lever.co/Zeta"}).status_code == 201
    assert [x["token"] for x in api.get("/api/sources").json()] == ["zeta"]
    assert api.put("/api/employers", json={"enabled": False}).status_code == 204
    assert api.get("/api/employers").json()["enabled"] is False


def test_changing_what_you_want_judges_old_listings_again(api, ready):
    kept = {
        k: add_job("http://x", canonical_key=k, title_key=k, status=k)
        for k in ("rejected", "eligible", "requires_review", "submitted")
    }
    mine = add_job("http://x", canonical_key="skip", title_key="skip", status="eligible")
    started = add_job("http://x", canonical_key="started", title_key="started", status="requires_review")
    with session_scope() as s:
        review.act(s, s.get_one(Internship, mine), "reject")
        s.add(Application(internship_id=started, checkpoint={}))
    body = api.get("/api/profile").json()["profile"]
    assert api.put("/api/profile", json=body).status_code == 200  # nothing changed
    assert get_job(kept["rejected"])[0].status == "rejected"
    body["preferences"]["description"] = "Climate work, no sales"
    assert api.put("/api/profile", json=body).status_code == 200
    now = {k: get_job(i)[0].status for k, i in kept.items()}
    assert now == {k: "submitted" if k == "submitted" else "discovered" for k in kept}
    assert get_job(mine)[0].status == "rejected" and get_job(started)[0].status == "requires_review"
    assert api.get("/api/overview").json()["setup"]["wanted"] is True


def test_automation_switches(api, ready):
    def now():
        with session_scope() as s:
            c = load_config(s)
            return c.mode, c.submission.auto_submit, c.platform("workday").submit

    old = api.get("/api/config").json()["config"]
    assert api.put("/api/automation", json={"fill": True, "submit": True}).status_code == 204
    assert now()[:2] == ("autonomous", True) and api.get("/api/overview").json()["real_submissions"] is True
    assert api.put("/api/automation", json={"fill": True, "submit": False}).status_code == 204
    assert now()[:2] == ("prepare", False)
    # A settings page opened while the switch was on is saved afterwards: the switch stays off.
    old["submission"]["auto_submit"], old["mode"] = True, "autonomous"
    assert api.put("/api/config", json=old).status_code == 204
    assert now()[:2] == ("prepare", False)
    assert api.put("/api/automation", json={"fill": False, "submit": False}).status_code == 204
    assert now()[:2] == ("discovery", False)


def test_turning_submitting_on_covers_every_site_but_keeps_exceptions(api):
    def policies():
        with session_scope() as s:
            return {k: v.submit for k, v in load_config(s).platforms.items()}

    api.put("/api/automation", json={"fill": True, "submit": True})
    assert set(policies().values()) == {"auto"} and len(policies()) >= 6
    c = api.get("/api/config").json()["config"]
    c["platforms"]["lever"]["submit"] = "review"
    api.put("/api/config", json=c)
    api.put("/api/automation", json={"fill": True, "submit": False})
    api.put("/api/automation", json={"fill": True, "submit": True})
    assert policies()["lever"] == "review" and policies()["ashby"] == "auto"
