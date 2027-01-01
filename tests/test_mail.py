"""Mailbox tracking: recognition, matching, OAuth and status changes. No real mailbox is contacted."""

import base64
import hashlib
import json
from datetime import timedelta
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from sqlalchemy import select

from internagent.config import get_secret, put_secret
from internagent.db.models import Application, Internship, MailMessage, Status, utcnow
from internagent.db.session import session_scope
from internagent.mail.classify import Mail, classify_mail, match_application
from internagent.mail.oauth import MailError, authorization_url, complete, fetch_recent
from internagent.mail.sync import apply_mail, sync_mail
from tests.conftest import add_job, get_job, set_config


def mail(subject, snippet="", sender="Acme Careers <no-reply@acme.com>", id="m1", ago=0):
    return Mail(id, sender, subject, snippet, utcnow() - timedelta(hours=ago))


@pytest.mark.parametrize(
    ("subject", "snippet", "expected"),
    [
        ("Thank you for applying to Acme", "We received your application.", "confirmation"),
        ("Your application was received", "", "confirmation"),
        ("Thanks for applying", "If there is a fit, we will reach out to schedule an interview.", "confirmation"),
        ("Thanks for applying", "Unfortunately, we are unable to respond to every applicant.", "confirmation"),
        ("Thank you for applying", "If selected, you may be invited to complete a coding challenge.", "confirmation"),
        ("Interview invitation", "Please book a time.", "interview"),
        ("Next steps", "We'd like to schedule a phone screen with you.", "interview"),
        ("Your HackerRank test", "You have 5 days.", "assessment"),
        ("Update on your application", "Unfortunately, we will not be moving forward.", "rejection"),
        ("Your application to Acme", "We have decided to move forward with other candidates.", "rejection"),
        ("Update", "Thank you for your interest. We won’t be proceeding with your application.", "rejection"),
        ("Congratulations!", "We are pleased to offer you the internship.", "offer"),
        ("We are excited to offer new courses", "Learn Python today", None),
        ("Weekly newsletter", "Ten tips for students", None),
    ],
)
def test_classify_mail(subject, snippet, expected):
    assert classify_mail(mail(subject, snippet)) == expected


def _job(id, company, title):
    from internagent.discovery.normalize import company_key

    return Internship(id=id, company=company, company_key=company_key(company), title=title)


def test_matching_needs_the_company_and_a_single_role():
    a, b, other = _job(1, "Acme, Inc.", "Data Science Intern"), _job(2, "Acme", "Backend Intern"), _job(3, "Zed", "X")
    assert match_application(mail("Thanks for applying"), [a, other]) is a
    assert match_application(mail("Thanks for applying", sender="x@gmail.com"), [a, other]) is None
    assert match_application(mail("Thanks for applying"), [a, b]) is None  # cannot tell which role
    assert match_application(mail("Your Backend Intern application"), [a, b]) is b


def submitted(portal_url="http://127.0.0.1:1", status="submitted", **kw):
    job = add_job(portal_url, status=status, company="Acme", **kw)
    with session_scope() as s:
        s.add(Application(internship_id=job, checkpoint={}, submit_started_at=utcnow() - timedelta(hours=10)))
    return job


def test_statuses_only_move_forward_and_mail_is_processed_once():
    job = submitted()
    interview = mail("Interview invitation from Acme", id="a", ago=2)
    assert apply_mail("gmail", [interview]) == 1
    assert get_job(job)[0].status == Status.INTERVIEW
    assert apply_mail("gmail", [interview, mail("Your Acme HackerRank test", id="b", ago=5)]) == 0
    assert get_job(job)[0].status == Status.INTERVIEW
    assert apply_mail("gmail", [mail("Acme update", "We have decided not to continue.", id="c")]) == 1
    assert get_job(job)[0].status == Status.EMPLOYER_REJECTED


def test_confirmation_email_settles_an_unconfirmed_submission():
    job = submitted(status="submission_unconfirmed")
    assert apply_mail("gmail", [mail("Thank you for applying to Acme", id="old", ago=48)]) == 0  # before this attempt
    assert get_job(job)[0].status == Status.SUBMISSION_UNCONFIRMED
    assert apply_mail("gmail", [mail("Thank you for applying to Acme", id="new", ago=9)]) == 1
    row, app = get_job(job)
    assert row.status == Status.SUBMITTED and app.submitted_at and app.confirmation["method"] == "email"


def test_mail_never_marks_something_that_was_not_sent():
    job = add_job("http://127.0.0.1:1", status="eligible", company="Acme")
    assert apply_mail("gmail", [mail("Thank you for applying to Acme")]) == 0
    assert get_job(job)[0].status == Status.ELIGIBLE


def _use(provider):
    def change(c):
        c.mail.provider, c.mail.client_id = provider, "client-123"

    set_config(change)


class Server:
    """Stands in for the identity provider and the mail API."""

    def __init__(self):
        self.forms, self.reads = [], []

    def __call__(self, request):
        url = str(request.url)
        if "token" in request.url.path:
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            self.forms.append(form)
            if form.get("code") == "bad":
                return httpx.Response(400, json={"error": "invalid_grant"})
            return httpx.Response(200, json={"access_token": "at-1", "refresh_token": "rt-1", "expires_in": 3600})
        assert request.headers["authorization"] == "Bearer at-1"
        assert request.method == "GET"
        self.reads.append(url)
        if url.endswith("g1") or "/g1?" in url:
            head = [
                {"name": "From", "value": "Acme <jobs@acme.com>"},
                {"name": "Subject", "value": "Interview request"},
            ]
            stamp = str(int(utcnow().timestamp() * 1000))
            return httpx.Response(
                200, json={"id": "g1", "snippet": "Acme", "internalDate": stamp, "payload": {"headers": head}}
            )
        if "gmail" in url:
            return httpx.Response(200, json={"messages": [{"id": "g1"}]})
        item = {
            "id": "o1",
            "subject": "Acme interview invitation",
            "bodyPreview": "",
            "receivedDateTime": utcnow().isoformat(),
            "from": {"emailAddress": {"name": "Acme", "address": "jobs@acme.com"}},
        }
        return httpx.Response(200, json={"value": [item]})


async def connect(server, code="good", state=None):
    with session_scope() as s:
        url = authorization_url(s, "http://localhost:8484/api/mail/callback")
    query = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
    await complete(code, state or query["state"], httpx.MockTransport(server))
    return query


@pytest.mark.parametrize("provider", ["gmail", "outlook"])
async def test_connect_and_sync(provider):
    _use(provider)
    job, server = submitted(), Server()
    query = await connect(server)
    verifier = server.forms[0]["code_verifier"]
    digest = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert query["code_challenge"] == digest and query["code_challenge_method"] == "S256"
    assert "send" not in query["scope"].lower() and "write" not in query["scope"].lower()
    assert await sync_mail(httpx.MockTransport(server)) == 1
    assert get_job(job)[0].status == Status.INTERVIEW
    with session_scope() as s:
        assert s.scalar(select(MailMessage.category)) == "interview"


async def test_oauth_state_is_checked_and_single_use():
    _use("gmail")
    server = Server()
    with pytest.raises(MailError):
        await connect(server, state="forged")
    assert server.forms == []
    query = await connect(server)
    with pytest.raises(MailError):
        await complete("good", query["state"], httpx.MockTransport(server))
    with pytest.raises(MailError, match="refused"):
        await connect(server, code="bad")


async def test_expired_access_is_refreshed_and_tokens_are_encrypted(env):
    _use("gmail")
    server = Server()
    await connect(server)
    with session_scope() as s:
        tokens = json.loads(get_secret(s, "mail_tokens")) | {"expires": 0}
        put_secret(s, "mail_tokens", json.dumps(tokens))
    await fetch_recent(transport=httpx.MockTransport(server))
    assert server.forms[-1]["grant_type"] == "refresh_token" and server.forms[-1]["refresh_token"] == "rt-1"
    assert b"rt-1" not in b"".join(p.read_bytes() for p in (env / "data").glob("internagent.db*"))
