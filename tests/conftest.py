from __future__ import annotations

import os
from datetime import date

import pytest

from internagent import settings as settings_mod
from internagent.db import session as db
from internagent.profile.schema import ProfileData
from internagent.security import crypto

POSTGRES = os.environ.get("TEST_DATABASE_URL")


@pytest.fixture(autouse=True)
def env(tmp_path, monkeypatch):
    """Every test gets its own data directory, key and database."""
    for name in ("DATABASE_URL", "ALLOW_REAL_SUBMISSIONS", "SECRET_KEY"):
        monkeypatch.delenv(f"INTERNAGENT_{name}", raising=False)
    monkeypatch.setenv("INTERNAGENT_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("INTERNAGENT_ADMIN_TOKEN", "test-token-for-pytest-only")
    monkeypatch.setenv("INTERNAGENT_ALLOW_LOCAL_PORTALS", "true")
    if POSTGRES:  # CI only; run without -n, the tests share this one database
        monkeypatch.setenv("INTERNAGENT_DATABASE_URL", POSTGRES)
    _reset()
    if POSTGRES:
        with db.get_engine().begin() as conn:
            conn.exec_driver_sql("DROP SCHEMA public CASCADE")
            conn.exec_driver_sql("CREATE SCHEMA public")
    db.migrate()
    yield tmp_path
    _reset()


def _reset():
    db.reset_engine()
    settings_mod.get_settings.cache_clear()
    crypto.reset_cache()


def make_profile(**over) -> ProfileData:
    data = {
        "personal": {
            "first_name": "Jordan",
            "last_name": "Rivera",
            "email": "jordan.rivera@example.edu",
            "phone": "+1 512 555 0142",
            "address": {
                "street": "12 Oak St",
                "city": "Austin",
                "state": "Texas",
                "postal_code": "78705",
                "country": "United States",
            },
        },
        "links": {"linkedin": "https://linkedin.com/in/jordan-example", "github": "https://github.com/jordan-example"},
        "education": [
            {
                "id": "ut",
                "school": "University of Texas at Austin",
                "degree": "Bachelor of Science",
                "degree_level": "bachelor",
                "majors": ["Computer Science"],
                "gpa": 3.7,
                "start": "2024-08-20",
                "graduation": "2028-05-15",
                "coursework": ["Data Structures", "Operating Systems", "Algorithms"],
            }
        ],
        "experience": [
            {
                "id": "lab",
                "company": "UT Robotics Lab",
                "title": "Undergraduate Research Assistant",
                "start": "2025-09-01",
                "bullets": [
                    "Built a Python pipeline that processes lidar logs, cutting analysis time from 40 minutes to 6 minutes",
                    "Wrote C++ unit tests for the motion planner",
                ],
                "skills": ["Python", "C++", "ROS"],
            }
        ],
        "projects": [
            {
                "id": "chess",
                "name": "ChessCoach",
                "bullets": ["Created a React and FastAPI web app that reviews chess games for 300 monthly users"],
                "skills": ["React", "FastAPI", "PostgreSQL"],
            }
        ],
        "skills": [{"name": "Python", "years": 3}, {"name": "C++", "years": 2}, {"name": "React"}, {"name": "SQL"}],
        "preferences": {
            "role_keywords": ["software", "backend", "data"],
            "countries": ["United States"],
            "terms": ["Summer 2027"],
            "willing_to_relocate": True,
            "available_from": "2027-05-24",
            "available_until": "2027-08-20",
            "desired_hourly_rate": "40",
        },
        "work_authorization": {
            "authorized_countries": ["United States"],
            "needs_sponsorship_now": False,
            "needs_sponsorship_future": False,
            "citizenships": ["United States"],
            "has_security_clearance": False,
        },
        "referral_source": "Company website",
        "policies": {
            "work_authorization": {"action": "answer"},
            "sponsorship": {"action": "answer"},
            "demographics": {"action": "decline"},
            "privacy_consent": {"action": "answer"},
            "attestation": {"action": "answer"},
            "signature": {"action": "answer"},
        },
    }
    return ProfileData.model_validate(data | over)


@pytest.fixture
def profile() -> ProfileData:
    return make_profile()


class FakeProvider:
    """Scripted model. Each reply is a dict, a raw string, or an exception to raise."""

    def __init__(self, *replies, kind="ollama", model="fake", price=0.0):
        from internagent.config import AIProvider

        self.config = AIProvider(kind=kind, model=model, input_cost_per_mtok=price, output_cost_per_mtok=price)
        self.replies, self.prompts = list(replies), []

    async def complete(self, system, user, schema, max_tokens):
        import json

        from internagent.ai.providers import RawCompletion

        self.prompts.append((system, user))
        reply = self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]
        if callable(reply):
            reply = reply(user)
        if isinstance(reply, Exception):
            raise reply
        return RawCompletion(reply if isinstance(reply, str) else json.dumps(reply), 100, 50)

    async def health(self):
        return "ok"


TODAY = date.today()


@pytest.fixture(scope="session")
def _portal_server():
    from tests.portal import Portal

    portal = Portal()
    yield portal
    portal.stop()


@pytest.fixture
def portal(_portal_server):
    import httpx

    httpx.post(_portal_server.url + "/_reset")
    return _portal_server


GROUNDED = "Built a Python pipeline that processes lidar logs, cutting analysis time from 40 minutes to 6 minutes."


def brain(user: str) -> dict:
    """A competent scripted model for end-to-end tests. It answers by looking at the prompt it was given."""
    if "Question:\n" in user:
        return {
            "sensitive": False,
            "fact_ids": ["exp-lab-0"],
            "can_answer": True,
            "answer": GROUNDED,
            "confidence": 0.9,
        }
    return {
        "requirements": [
            {"quote": "Experience with Python", "mandatory": True, "fact_ids": ["exp-lab-0"], "status": "met"}
        ],
        "skill_alignment": "strong",
        "role_fit": "strong",
        "confidence": 0.9,
    }


def add_job(portal_url: str, platform="greenhouse", *, job="1", mode="", status="queued", company=None, **over) -> int:
    """Insert an internship that points at a mock portal."""
    from mock_portals.app import JD

    from internagent.db.models import Internship
    from internagent.discovery.normalize import company_key, title_key

    title, name, loc, html = JD[job]
    company = company or f"{name} {platform.title()}"
    url = f"{portal_url}/{platform}/jobs/{job}" + (f"?mode={mode}" if mode else "")
    row = {
        "company": company,
        "company_key": company_key(company),
        "title": title,
        "title_key": title_key(title),
        "description": html,
        "locations": [loc],
        "apply_url": url,
        "canonical_key": url,
        "url": url,
        "platform": platform,
        "status": status,
        "terms": ["Summer 2027"],
        "extra": {},
        "untrusted_flags": [],
    }
    with db.session_scope() as s:
        item = Internship(**(row | over))
        s.add(item)
        s.flush()
        return item.id


@pytest.fixture
def ready(profile):
    """A configured, running, autonomous installation. Real submissions stay off."""
    from internagent.answers.resolver import save_approved
    from internagent.blobs import put_blob
    from internagent.config import AgentState, Mode, PlatformPolicy, load_config, save_config
    from internagent.db.models import Resume
    from internagent.profile.service import save_profile
    from tests.portal import PDF

    with db.session_scope() as s:
        save_profile(s, profile)
        blob = put_blob(s, PDF, "application/pdf")
        s.add(
            Resume(
                name="General",
                filename="resume.pdf",
                keywords=[],
                text="Python C++ React",
                is_default=True,
                blob_id=blob.id,
            )
        )
        save_approved(s, "Have you previously worked for Medlane?", "No", "Medlane")
        config = load_config(s)
        config.mode, config.agent_state = Mode.AUTONOMOUS, AgentState.RUNNING
        config.submission.min_seconds_between = 0
        config.submission.review_generated_text = False
        config.discovery.respect_robots = False
        config.discovery.find_employers = False  # tests never use the network
        config.platforms = {
            n: PlatformPolicy(submit="auto") for n in ("greenhouse", "lever", "ashby", "generic", "smartrecruiters")
        }
        save_config(s, config)
    return profile


def set_config(change) -> None:
    from internagent.config import load_config, save_config

    with db.session_scope() as s:
        config = load_config(s)
        change(config)
        save_config(s, config)


def get_job(job_id: int):
    from internagent.db.models import Internship

    with db.session_scope() as s:
        job = s.get(Internship, job_id)
        app = job.application
        s.expunge_all()
        return job, app
