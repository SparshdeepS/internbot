"""One application per role, and matching against what the applicant wrote."""

import pytest
from sqlalchemy import select

from internagent.ai.service import AIService
from internagent.db.models import Internship, Status
from internagent.db.session import session_scope
from internagent.discovery.normalize import title_key
from internagent.events import transition
from internagent.matching.evaluator import Evaluation, decide, score
from internagent.matching.rules import apply_rules, title_matches
from internagent.matching.wishes import clean, title_words
from internagent.pipeline import control, review
from internagent.pipeline.scheduler import tick
from internagent.pipeline.stages import Stages
from tests.conftest import FakeProvider, add_job, get_job, make_profile, set_config
from tests.test_matching_ai import CFG, evaluation, job


def add(key: str, title="Software Engineering Intern", status="discovered", **kw) -> int:
    return add_job(
        "http://x", status=status, company="KLA", canonical_key=key, title=title, title_key=title_key(title), **kw
    )


class Judge:
    """Stands in for the model and counts how often it is asked."""

    def __init__(self, monkeypatch, value=90):
        from internagent.pipeline import stages

        self.asked = 0

        async def evaluate(*_):
            self.asked += 1
            return {"score": value}

        monkeypatch.setattr(stages, "evaluate", evaluate)


async def test_copies_of_a_role_are_skipped_before_the_model_is_asked(ready, monkeypatch):
    judge, run = Judge(monkeypatch), Stages(None, None, None)
    ids = [
        add("1", locations=["Milpitas, CA"]),
        add("2", locations=["Ann Arbor, MI"]),
        add("3", title="Software Engineer Intern - Austin", locations=["Austin, TX"]),
    ]
    for i in ids:
        await run.do_evaluate(i)
    assert [get_job(i)[0].status for i in ids] == ["eligible", "rejected", "rejected"]
    assert get_job(ids[1])[0].status_reason == f"same role as another listing (#{ids[0]})"
    assert judge.asked == 1


@pytest.mark.parametrize(
    ("first", "second"),
    [
        ({"terms": ["Summer 2027"]}, {"terms": ["Fall 2027"]}),
        ({}, {"title": "Data Engineering Intern"}),
        ({"title": "Intern"}, {"title": "Intern"}),
    ],
)
async def test_different_internships_are_not_taken_for_copies(ready, monkeypatch, first, second):
    Judge(monkeypatch)
    for i in (a := add("1", **first), b := add("2", **second)):
        await Stages(None, None, None).do_evaluate(i)
    for i in (a, b):
        assert not get_job(i)[0].status_reason.startswith(control.SAME_ROLE)


async def test_copies_already_waiting_are_prepared_once(ready, monkeypatch):
    """Two copies can be judged at the same moment. The check before preparing catches that."""
    opened = []

    async def guarded(self, internship_id, app_id, mode):
        opened.append(internship_id)

    monkeypatch.setattr(Stages, "_guarded", guarded)
    ids = [add(str(n), status="queued") for n in range(4)]
    for i in reversed(ids):
        await Stages(None, None, None).do_apply(i)
    assert opened == [ids[0]]
    assert [get_job(i)[0].status for i in ids[1:]] == ["rejected"] * 3


@pytest.mark.parametrize("status", ["submitted", "submission_unconfirmed", "interview", "employer_rejected"])
async def test_a_reposted_role_is_not_offered_again_after_applying(ready, monkeypatch, status):
    Judge(monkeypatch)
    add("old", status=status)
    again = add("new")
    await Stages(None, None, None).do_evaluate(again)
    assert get_job(again)[0].status == Status.REJECTED


async def test_skipping_a_role_skips_its_copies_but_the_applicant_can_overrule(ready, monkeypatch):
    Judge(monkeypatch)
    opened = []

    async def guarded(self, internship_id, app_id, mode):
        opened.append(internship_id)

    monkeypatch.setattr(Stages, "_guarded", guarded)
    first, copy = add("1", status="eligible"), add("2")
    with session_scope() as s:
        review.act(s, s.get_one(Internship, first), "reject")
    await Stages(None, None, None).do_evaluate(copy)
    assert get_job(copy)[0].status_reason == "same role as another listing that you skipped"
    with session_scope() as s:
        review.act(s, s.get_one(Internship, copy), "prepare")
    await Stages(None, None, None).do_apply(copy, requested=True)
    assert opened == [copy]


async def test_a_copy_gets_its_chance_when_the_first_listing_closes(ready, monkeypatch):
    Judge(monkeypatch)
    first, copy = add("1"), add("2")
    for i in (first, copy):
        await Stages(None, None, None).do_evaluate(i)
    with session_scope() as s:
        assert control.release_copies(s) == 0
        transition(s, s.get_one(Internship, first), Status.CLOSED)
    with session_scope() as s:
        assert control.release_copies(s) == 1
    assert get_job(copy)[0].status == Status.DISCOVERED


@pytest.mark.parametrize(
    ("fit", "status"), [("strong", Status.ELIGIBLE), ("partial", Status.REQUIRES_REVIEW), ("weak", Status.REJECTED)]
)
def test_the_description_decides_what_fits(fit, status):
    p, j = make_profile(), job("Requirements:\nExperience with Python\nWork with data and software teams")
    ev = evaluation(("Experience with Python", True, ["exp-lab-0"], "met")).model_copy(update={"role_fit": fit})
    assert isinstance(ev, Evaluation)
    p.preferences.description = "Backend work. No sales."
    result = score(ev, j, p, apply_rules(j, p, CFG), CFG)
    got, why = decide(result, j, CFG)
    assert got == status
    if fit == "weak":
        assert "not the kind of internship you described" in why


def test_title_words_are_cleaned():
    assert clean(["healthcare data science", "data science"]) == ["data science"]
    assert clean(
        ["Backend Intern", "backend", "Data Science Internship, Summer 2027", "Engineer", "ML", "intern", "x"]
    ) == [
        "backend",
        "data science",
        "ml",
    ]


@pytest.mark.parametrize(
    "other",
    [
        {"company_key": "k l a"},
        {"title": "Software Engineering Intern - Austin", "title_key": title_key("Software Engineering Intern Austin")},
    ],
)
async def test_finish_it_with_me_opens_no_window_for_a_role_already_applied_to(ready, monkeypatch, other):
    opened = []

    async def guarded(self, internship_id, app_id, mode):
        opened.append(internship_id)

    monkeypatch.setattr(Stages, "_guarded", guarded)
    monkeypatch.setattr("internagent.pipeline.stages.has_display", lambda: True)
    done = add_job("http://x", status="submitted", canonical_key="1", **(
        {"company": "KLA", "title": "Software Engineering Intern", "title_key": title_key("Software Engineering Intern"), "locations": ["Austin, TX"]} | other))  # fmt: skip
    mine = add("2", status="eligible")
    await Stages(None, None, None).do_assist(mine)
    row, app = get_job(mine)
    assert opened == [] and app is None
    assert row.status == "requires_review" and f"(#{done})" in row.status_reason


async def test_title_words_are_asked_again_when_useless():
    fake = FakeProvider({"words": ["intern", "engineer"]}, {"words": ["backend", "platform"]})
    assert await title_words(AIService([fake]), "Backend work") == ["backend", "platform"]
    assert len(fake.prompts) == 2


async def test_the_whole_queue_ends_with_one_application_per_role(ready, monkeypatch):
    Judge(monkeypatch)
    set_config(lambda c: setattr(c.submission, "daily_limit", 50))
    for n in range(12):
        add(f"s{n}")
        add(f"d{n}", title="Data Science Intern")
    run = Stages(None, None, None)
    with session_scope() as s:
        ids = list(s.scalars(select(Internship.id)))
    for i in ids:
        await run.do_evaluate(i)
    tick()
    with session_scope() as s:
        queued = s.scalars(select(Internship.title).where(Internship.status == Status.QUEUED)).all()
    assert sorted(queued) == ["Data Science Intern", "Software Engineering Intern"]


@pytest.mark.parametrize(
    ("word", "title", "hit"),
    [
        ("data engineering", "Data Engineer Intern", True),
        ("Data Engineer", "Data Engineering Intern", True),
        ("engineering", "Engineer Intern", True),
        ("events", "Event Planning Intern", True),
        ("sales", "Sales Intern", True),
        ("business", "Business Intern", True),
        ("data engineering", "Data Entry Intern", False),
        ("ai", "Retail Intern", False),
    ],
)
def test_title_words_match_both_forms(word, title, hit):
    p = make_profile()
    p.preferences.role_keywords = [word]
    assert title_matches(title, p) is hit
