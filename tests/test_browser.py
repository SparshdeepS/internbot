"""Form reading, filling and submission against mock copies of each platform."""

from __future__ import annotations

import pytest

from internagent.ai.service import AIService
from internagent.answers.resolver import question_key
from internagent.automation.runner import SubmitBlocked
from tests.conftest import FakeProvider, make_profile
from tests.portal import PDF, RecordingHooks, drive

pytestmark = pytest.mark.browser

PROJECT = "I created ChessCoach, a React and FastAPI web app that reviews chess games for 300 monthly users."


def writer():
    return AIService(
        [
            FakeProvider(
                {
                    "sensitive": False,
                    "fact_ids": ["prj-chess-0"],
                    "can_answer": True,
                    "answer": PROJECT,
                    "confidence": 0.9,
                }
            )
        ]
    )


async def test_greenhouse_full_submission(portal, profile):
    out, hooks = await drive(f"{portal.url}/greenhouse/jobs/1", profile)
    assert out.kind == "submitted", (out.detail, out.items)
    assert "Thank you for applying" in out.evidence["text"]
    assert hooks.marker == 1 and hooks.cleared == 0
    [sub] = portal.submissions
    d = sub["data"]
    assert (d["first_name"], d["last_name"], d["email"]) == ("Jordan", "Rivera", "jordan.rivera@example.edu")
    assert d["candidate-location"] == "Austin, Texas, United States"
    assert d["school--0"] == "University of Texas at Austin" and d["degree--0"] == "Bachelor's Degree"
    assert d["question_3"] == "Yes" and d["question_4"] == "No"
    assert d["question_5[]"] == "1", "only the Summer 2027 box"
    assert d["question_6"] == "May 2028", "conditional question that appeared after an earlier answer"
    assert d["resume"] == {"filename": "resume.pdf", "size": len(PDF), "pdf": True}
    assert d["gender"] == d["veteran_status"] == "I don't wish to answer"
    assert d["website_url"] == "", "honeypot stays empty"


async def test_lever_survives_resume_parser_overwriting_fields(portal, profile):
    out, _ = await drive(f"{portal.url}/lever/jobs/1", profile)
    assert out.kind == "submitted", (out.detail, out.items)
    d = portal.submissions[0]["data"]
    assert d["name"] == "Jordan Rivera"
    assert d["selectedLocation"] == "Austin, TX, USA", "must be picked from suggestions, in the right state"
    assert d["cards[0][field0]"] == "Yes" and d["cards[1][field0]"] == "Bachelor’s"
    assert d["cards[9][field0]"] == ["Python", "C++"]
    assert d["eeo[gender]"] == "X" and d["consent[store]"] == "1"


async def test_ashby_button_pairs_and_generated_answer(portal, profile):
    out, _ = await drive(f"{portal.url}/ashby/jobs/1", profile, ai=writer())
    assert out.kind == "submitted", (out.detail, out.items)
    d = portal.submissions[0]["data"]
    assert d["auth"] == "Yes" and d["why"] == PROJECT and d["gh"] == "https://github.com/jordan-example"


async def test_generated_prose_waits_for_review_by_default(portal, profile):
    out, hooks = await drive(f"{portal.url}/ashby/jobs/1", profile, ai=writer(), review_generated=True)
    assert out.kind == "review" and hooks.marker == 0 and not portal.submissions
    [item] = [i for i in out.items if i["category"] == "generated"]
    assert item["suggestion"] == PROJECT


async def test_smartrecruiters_shadow_dom_two_steps(portal, profile):
    out, hooks = await drive(f"{portal.url}/smartrecruiters/jobs/1", profile)
    assert out.kind == "submitted", (out.detail, out.items)
    d = portal.submissions[0]["data"]
    assert (d["firstName"], d["city"], d["reloc"], d["privacy"]) == ("Jordan", "Austin", "yes", "on")


async def test_workday_account_wizard_and_repeated_sections(portal, profile):
    hooks = RecordingHooks()
    out, _ = await drive(f"{portal.url}/workday/jobs/1", profile, hooks=hooks, allow_account_creation=True)
    assert out.kind == "submitted", (out.detail, out.items)
    d = portal.submissions[0]["data"]
    assert d["country"] == "United States of America" and d["ptype"] == "Mobile" and d["sponsor"] == "No"
    assert d["exp1_title"] == "Undergraduate Research Assistant" and d["exp1_company"] == "UT Robotics Lab"
    assert (d["exp1_from_m"], d["exp1_from_y"], d["exp1_current"]) == ("09", "2025", "on")
    assert d["edu1_school"] == "University of Texas at Austin" and d["edu1_degree"] == "Bachelors"
    saved = hooks.accounts["127.0.0.1"]
    assert len(saved["password"]) >= 16 and saved["storage_state"]


async def test_workday_stops_when_account_creation_is_off(portal, profile):
    out, _ = await drive(f"{portal.url}/workday/jobs/1", profile)
    assert out.kind == "review" and "account creation is off" in out.detail


async def test_generic_iframe_form(portal, profile):
    approved = {question_key("Have you previously worked for Medlane?", "Medlane"): (1, "", "No")}
    out, _ = await drive(f"{portal.url}/generic/jobs/1", profile, approved=approved)
    assert out.kind == "submitted", (out.detail, out.items)
    d = portal.submissions[0]["data"]
    assert (d["n"], d["g"], d["s"], d["prev"], d["cert"], d["sig"]) == (
        "Jordan Rivera",
        "2028-05",
        "2027-05-24",
        "No",
        "on",
        "Jordan Rivera",
    )


@pytest.mark.parametrize(
    ("mode", "kind", "text"),
    [
        ("captcha", "review", "CAPTCHA"),
        ("captcha_after", "review", "CAPTCHA"),
        ("closed", "closed", "closed"),
        ("reject", "unconfirmed", "no confirmation"),
        ("silent", "unconfirmed", "no confirmation"),
        ("badge", "submitted", "confirmed"),
        ("slow", "submitted", "confirmed"),
    ],
)
async def test_outcomes_are_reported_honestly(portal, profile, monkeypatch, mode, kind, text):
    monkeypatch.setattr("internagent.automation.runner.CONFIRM_SECONDS", 6)
    out, hooks = await drive(f"{portal.url}/greenhouse/jobs/1?mode={mode}", profile)
    assert out.kind == kind and text in out.detail, (out.kind, out.detail, out.items)
    if mode == "captcha_after":
        assert hooks.marker == hooks.cleared == 1, "nothing was sent, so the marker is withdrawn"
    if kind == "unconfirmed":
        assert hooks.cleared == 0, "a request went out, so it may have been received"


async def test_missing_policy_goes_to_review_and_never_submits(portal):
    profile = make_profile(policies={})
    out, hooks = await drive(f"{portal.url}/greenhouse/jobs/1", profile)
    assert out.kind == "review" and hooks.marker == 0 and not portal.submissions
    assert {"work_authorization", "sponsorship"} <= {i["category"] for i in out.items}


async def test_prepare_mode_fills_but_does_not_submit(portal, profile):
    out, hooks = await drive(f"{portal.url}/greenhouse/jobs/1", profile, mode="prepare")
    assert out.kind == "ready" and hooks.marker == 0 and not portal.submissions and out.screenshot


async def test_blocked_submit_is_reported(portal, profile):
    hooks = RecordingHooks()
    hooks.block = SubmitBlocked("the daily limit is reached")
    out, _ = await drive(f"{portal.url}/greenhouse/jobs/1", profile, hooks=hooks)
    assert out.kind == "review" and "daily limit" in out.detail and not portal.submissions


async def test_pages_cannot_reach_private_addresses(portal, profile, monkeypatch):
    monkeypatch.setenv("INTERNAGENT_ALLOW_LOCAL_PORTALS", "false")
    from internagent.settings import get_settings

    get_settings.cache_clear()
    out, _ = await drive(f"{portal.url}/greenhouse/jobs/1", profile)
    assert out.kind == "failed" and "local addresses are blocked" in out.detail
