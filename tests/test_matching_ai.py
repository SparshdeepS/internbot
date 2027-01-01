"""Eligibility rules, scoring, and the checks around model output."""

import json
from types import SimpleNamespace

import httpx
import pytest
from pydantic import BaseModel, Field
from sqlalchemy import func, select

from internagent.ai.providers import (
    AnthropicProvider,
    OllamaProvider,
    OpenAICompatibleProvider,
    ProviderError,
    loads_object,
    wire_schema,
)
from internagent.ai.service import AIInvalid, AIService, AIUnavailable
from internagent.config import AIProvider, AppConfig
from internagent.db.models import AIUsage, Internship, Status
from internagent.db.session import session_scope
from internagent.discovery.normalize import company_key
from internagent.matching.evaluator import Evaluation, decide, evaluate, score
from internagent.matching.rules import apply_rules
from tests.conftest import FakeProvider, make_profile, set_config

CFG = AppConfig()


def job(description="Build Python services.", title="Software Engineering Intern", **kw):
    base = {
        "company": "Acme",
        "company_key": company_key("Acme"),
        "title": title,
        "description": description,
        "locations": ["Austin, TX"],
        "terms": ["Summer 2027"],
        "extra": {},
        "untrusted_flags": [],
        "remote": False,
    }
    return Internship(**(base | kw))


def rejected(j, **profile):
    return [c["name"] for c in apply_rules(j, make_profile(**profile), CFG).checks if c["status"] == "not_met"]


PREFS = make_profile().preferences.model_dump()
WORK = make_profile().work_authorization.model_dump()


def test_a_suitable_role_passes_every_rule():
    assert rejected(job("You are pursuing a Bachelor's degree. Graduating between December 2027 and June 2029.")) == []


@pytest.mark.parametrize(
    ("kwargs", "profile", "rule"),
    [
        ({"description": "Must be currently pursuing a PhD in Computer Science."}, {}, "degree"),
        ({"description": "Expected graduation between December 2026 and June 2027."}, {}, "graduation"),
        ({"description": "Minimum GPA of 3.9 required."}, {}, "gpa"),
        ({"terms": ["Fall 2027"]}, {}, "term"),
        ({"locations": ["Berlin, Germany"]}, {}, "country"),
        ({"locations": ["New York, NY"]}, {"preferences": PREFS | {"locations": ["Austin"], "willing_to_relocate": False}}, "location"),
        ({}, {"preferences": PREFS | {"excluded_companies": ["ACME Inc."]}}, "company"),
        ({"compensation": "$18 per hour"}, {"preferences": PREFS | {"minimum_hourly_usd": 25}}, "pay"),
        ({"description": "We are unable to sponsor visas for this role."}, {"work_authorization": WORK | {"needs_sponsorship_future": True}}, "sponsorship"),
        ({"description": "U.S. citizenship is required."}, {"work_authorization": WORK | {"citizenships": ["India"]}}, "citizenship"),
        ({"title": "Marketing Intern", "description": "Plan campaigns."}, {}, "role"),
    ],
)  # fmt: skip
def test_hard_rules_reject(kwargs, profile, rule):
    assert rejected(job(**kwargs), **profile) == [rule]


def test_preferred_qualifications_never_reject():
    text = "Requirements:\nPursuing a Bachelor's degree\n\nPreferred qualifications:\nPursuing a PhD\nMinimum GPA 3.95\nGraduating in 2026"
    assert rejected(job(text)) == []


def evaluation(*reqs, **kw):
    base = {"skill_alignment": "strong", "role_fit": "strong", "confidence": 0.9}
    return Evaluation(requirements=[dict(zip(("quote", "mandatory", "fact_ids", "status"), r, strict=True)) for r in reqs], **(base | kw))  # fmt: skip


POSTING = "Requirements:\nExperience with Python\nExperience with Rust\n\nNice to have:\nExperience with Kubernetes"


def judge(ev, text=POSTING):
    p, j = make_profile(), job(text)
    return score(ev, j, p, apply_rules(j, p, CFG), CFG), j


def test_invented_requirements_and_facts_do_not_count():
    result, _ = judge(
        evaluation(
            ("10 years of COBOL", True, [], "not_met"),
            ("Experience with Python", True, ["exp-lab-0"], "met"),
            ("Experience with Rust", True, ["no-such-fact"], "met"),
        )
    )
    assert [(r["quote"], r["status"]) for r in result["requirements"]] == [
        ("Experience with Python", "met"),
        ("Experience with Rust", "not_met"),
    ]


def test_missing_mandatory_skill_goes_to_a_person_but_preferred_does_not():
    ok = ("Experience with Python", True, ["exp-lab-0"], "met")
    missing, j = judge(evaluation(ok, ("Experience with Rust", True, [], "not_met")))
    assert decide(missing, j, CFG)[0] == Status.REQUIRES_REVIEW
    assert "Not met: “Experience with Rust”" in missing["summary"]
    # The model called a nice-to-have mandatory. The posting decides.
    fine, j = judge(evaluation(ok, ("Experience with Kubernetes", True, [], "not_met")))
    assert decide(fine, j, CFG)[0] == Status.ELIGIBLE


def test_a_role_nobody_asked_for_is_never_prepared_by_itself():
    ev = evaluation(("Experience with Python", True, ["exp-lab-0"], "met"))
    p = make_profile()
    for title, status in (("Merchandising Intern", Status.REQUIRES_REVIEW), ("Data Intern", Status.ELIGIBLE)):
        j = job("Requirements:\nExperience with Python\nWork with data and software teams", title)
        assert decide(score(ev, j, p, apply_rules(j, p, CFG), CFG), j, CFG)[0] == status


def test_explanation_follows_the_rules_not_the_model():
    text = "Requirements:\nGraduating between December 2027 and June 2029\nExperience with Python"
    result, _ = judge(evaluation(("Graduating between December 2027 and June 2029", True, [], "not_met")), text)
    assert result["requirements"][0]["status"] == "met" and "You meet 1 of 1" in result["summary"]


def test_low_confidence_and_suspicious_postings_need_review():
    ok = ("Experience with Python", True, ["exp-lab-0"], "met")
    unsure, j = judge(evaluation(ok, confidence=0.3))
    assert decide(unsure, j, CFG)[0] == Status.REQUIRES_REVIEW
    sure, j = judge(evaluation(ok))
    assert decide(sure, j, CFG)[0] == Status.ELIGIBLE
    j.untrusted_flags = ["override"]
    assert decide(sure, j, CFG)[0] == Status.REQUIRES_REVIEW
    weak, j = judge(evaluation(("Experience with Rust", True, [], "not_met"), skill_alignment="weak", role_fit="weak"))
    assert decide(weak, j, CFG)[0] == Status.REJECTED


async def test_evaluation_prompt_has_no_contact_details_and_is_cached():
    provider = FakeProvider(evaluation(("Experience with Python", True, ["exp-lab-0"], "met")).model_dump())
    p, j, ai = make_profile(), job(POSTING), AIService([provider])
    for _ in range(2):
        assert (await evaluate(ai, j, p, apply_rules(j, p, CFG), CFG))["score"] >= 80
    assert len(provider.prompts) == 1
    sent = " ".join(provider.prompts[0])
    assert not any(x in sent for x in ("example.edu", "555", "12 Oak", "Rivera"))


# -- the service ------------------------------------------------------------------------------------


class Out(BaseModel):
    n: int = Field(ge=0, le=10)


async def test_invalid_output_is_returned_to_the_model_with_the_reason():
    p = FakeProvider("not json", {"n": 99}, {"n": 3})
    set_config(lambda c: setattr(c.ai, "max_retries", 2))
    result = await AIService([p]).run("t", "s", "u", Out)
    assert result.value.n == 3 and "rejected" in p.prompts[2][1] and "10" in p.prompts[2][1]


async def test_fallback_after_invalid_uncertain_or_unreachable(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", _no_sleep)
    good = {"n": 7}
    for first in ("garbage", ProviderError("down"), {"n": 1}):
        primary, fallback = FakeProvider(first), FakeProvider(good, model="backup")
        result = await AIService([primary, fallback]).run("t", "s", "u", Out, accept=lambda o: o.n > 5)
        assert result.value.n == 7 and result.used_fallback and result.model == "backup"


async def _no_sleep(*_):
    return None


async def test_errors_are_told_apart(monkeypatch):
    monkeypatch.setattr("asyncio.sleep", _no_sleep)
    with pytest.raises(AIInvalid):
        await AIService([FakeProvider("nope")]).run("t", "s", "u", Out)
    with pytest.raises(AIUnavailable):
        await AIService([FakeProvider(ProviderError("down"))]).run("t", "s", "u", Out)


async def test_budget_stops_paid_models_only():
    set_config(lambda c: setattr(c.ai, "monthly_budget_usd", 0.0001))
    paid = FakeProvider({"n": 1}, kind="anthropic", model="paid", price=10)
    await AIService([paid]).run("t", "s", "first", Out)
    with pytest.raises(AIUnavailable, match="budget"):
        await AIService([paid]).run("t", "s", "second", Out)
    assert (await AIService([FakeProvider({"n": 2}), paid]).run("t", "s", "third", Out)).value.n == 2
    with session_scope() as s:
        assert s.scalar(select(func.sum(AIUsage.cost_usd))) == pytest.approx(150 * 10 / 1e6)


def test_loads_object():
    assert loads_object('Sure!\n```json\n{"a": 1}\n```') == {"a": 1}
    for bad in ("", "[1]", "{broken"):
        with pytest.raises(ValueError):
            loads_object(bad)


# -- wire formats -----------------------------------------------------------------------------------


async def test_ollama_and_openai_requests():
    seen = {}

    def handler(request):
        seen[request.url.path] = (json.loads(request.content), request.headers)
        if request.url.path == "/api/chat":
            return httpx.Response(200, json={"message": {"content": '{"n": 1}'}, "prompt_eval_count": 5, "eval_count": 2, "done_reason": "stop"})  # fmt: skip
        return httpx.Response(200, json={"choices": [{"message": {"content": '{"n": 2}'}, "finish_reason": "stop"}], "usage": {"prompt_tokens": 6, "completion_tokens": 3}})  # fmt: skip

    transport = httpx.MockTransport(handler)
    schema = Out.model_json_schema()
    ollama = OllamaProvider(AIProvider(kind="ollama", model="q", base_url="http://llm:11434"), None, transport)
    raw = await ollama.complete("s", "u", schema, 100)
    assert (raw.text, raw.input_tokens, raw.output_tokens) == ('{"n": 1}', 5, 2)
    assert seen["/api/chat"][0]["format"]["type"] == "object" and seen["/api/chat"][0]["stream"] is False
    compatible = OpenAICompatibleProvider(
        AIProvider(kind="openai_compatible", model="q", base_url="http://llm/v1"), "key-1", transport
    )
    assert (await compatible.complete("s", "u", schema, 100)).text == '{"n": 2}'
    body, headers = seen["/v1/chat/completions"]
    assert body["response_format"]["type"] == "json_schema" and headers["authorization"] == "Bearer key-1"


async def test_claude_request_and_refusal():
    sent = []

    class Messages:
        stop = "end_turn"

        async def create(self, **kw):
            sent.append(kw)
            block = SimpleNamespace(type="text", text='{"n": 4}')
            return SimpleNamespace(stop_reason=self.stop, content=[block], usage=SimpleNamespace(input_tokens=9, output_tokens=4))  # fmt: skip

    fake = SimpleNamespace(messages=Messages())
    provider = AnthropicProvider(AIProvider(kind="anthropic", model="claude-opus-5-6"), client=fake)
    assert (await provider.complete("s", "u", Out.model_json_schema(), 100)).text == '{"n": 4}'
    request = sent[0]
    assert request["output_config"]["format"]["type"] == "json_schema"
    assert not {"temperature", "top_p", "thinking", "tools"} & set(request)
    Messages.stop = "refusal"
    assert (await provider.complete("s", "u", Out.model_json_schema(), 100)).text == ""


def test_wire_schema_is_strict():
    schema = wire_schema(Evaluation.model_json_schema())
    assert schema["additionalProperties"] is False and set(schema["required"]) == set(schema["properties"])
    assert "maxLength" not in json.dumps(schema)
