"""Maps question wording to an intent. Sensitive intents are tested first and can never reach a model."""

from __future__ import annotations

import re

_S = lambda p: re.compile(p, re.I)  # noqa: E731

# Order matters: the first hit wins, and more specific patterns come first.
SENSITIVE: list[tuple[str, re.Pattern[str]]] = [
    ("sponsorship", _S(r"\bsponsor|\bvisas?\b|immigration|h-?1b|\bcpt\b|\bopt\b(?![- ](?:in|out))|work permit")),
    (
        "work_authorization",
        _S(
            r"authori[sz](?:ed|ation)\b.{0,40}\bwork|work\b.{0,20}\bauthori[sz]|(?:eligible|eligibility|right|entitled|permitted|able)\b.{0,15}\bto (?:legally )?work\b.{0,30}\b(?:in|for)\b|legally (?:work|employ)"
        ),
    ),
    ("security_clearance", _S(r"\bclearance\b")),
    (
        "citizenship",
        _S(
            r"citizen|nationalit|permanent resident|green card|u\.?\s?s\.? persons?\b|export control|\bitar\b|\bear99\b|protected individual|country of birth|\bcountr(?:y|ies)\b.{0,30}passport"
        ),
    ),
    (
        "criminal_history",
        _S(
            r"convict|felon|criminal|misdemeanou?r|\barrest|background (?:check|screen|investigation)|drug (?:test|screen)|pending charges"
        ),
    ),
    (
        "demographics",
        _S(
            r"\bgender\b|\brace\b|ethnic|hispanic|latin[oaxe]|veteran|military|disabilit|sexual orientation|transgender|pronouns?|lgbt|\bsex\b|date of birth|birth ?date|(?<!years of )\bage\b(?! of 1[6-8])|\bmarital|religio|first[- ]generation|\baccommodation"
        ),
    ),
    (
        "signature",
        _S(
            r"signature|\bsign (?:your|here|below)|e-?sign|(?:type|enter|print)\b.{0,30}\bname\b.{0,40}\b(?:sign|certif|acknowledg|agree)|today'?s date|date signed"
        ),
    ),
    (
        "marketing_consent",
        _S(
            r"(?:text|sms|whatsapp|email|marketing)\b.{0,20}\b(?:messages?|updates?|communications?|alerts?)|future (?:job |career |employment )?opportunit|talent (?:community|network|pool)|newsletter|other (?:roles|positions|openings)\b.{0,30}\b(?:consider|contact)|opt[- ]in"
        ),
    ),
    (
        "privacy_consent",
        _S(
            r"privacy|gdpr|ccpa|data (?:processing|protection|retention)|personal (?:data|information)|consent\b.{0,60}\b(?:process|stor|collect|retain|use of)|california residents?"
        ),
    ),
    (
        "attestation",
        _S(
            r"\bcertif(?:y|ies)\b|\battest|true,? (?:and|&|,) ?(?:complete|correct|accurate)|accurate and complete|\bi (?:hereby )?(?:declare|affirm|confirm|understand)\b"
        ),
    ),
    (
        "legal_declaration",
        _S(
            r"non-?(?:compete|solicit|disclosure)|arbitrat|\bterms (?:and|&|of)\b|\bi (?:agree|acknowledge|consent|accept)\b|acknowledg|restrictive covenant|conflicts? of interest|government (?:official|employee)|public official|related to|relatives?\b|family member|contractual (?:obligation|restriction)|agreement\b.{0,40}\b(?:employer|restrict|prevent)|\b(?:over|under|at least) (?:the age of )?1[6-8]\b|1[6-8] years (?:of age|old)|sanction|ai (?:tools?|policy|usage)\b.{0,40}\b(?:interview|application)"
        ),
    ),
]

INTENTS: list[tuple[str, re.Pattern[str]]] = [
    ("resume", _S(r"^(?:attach |upload |your )*(?:resume|résumé|cv|curriculum vitae)\b")),
    ("cover_letter", _S(r"cover letter")),
    ("transcript", _S(r"transcript")),
    (
        "previously_employed",
        _S(
            r"(?:previously|ever|formerly|currently|before)\b.{0,30}\b(?:work|employ|intern)(?:ed)?\b.{0,30}\b(?:for|at|by|with)\b|former employee|worked (?:at|for) .{1,40} (?:before|previously|in the past)"
        ),
    ),
    ("previously_applied", _S(r"(?:previously|ever|before)\b.{0,30}\b(?:appl|interview)")),
    ("preferred_name", _S(r"preferred (?:first )?name|nick ?name|goes? by|like to be called")),
    ("first_name", _S(r"(?:first|given|legal first) name")),
    ("middle_name", _S(r"middle (?:name|initial)")),
    ("last_name", _S(r"(?:last|family) name|surname")),
    ("email", _S(r"\be-?mail\b")),
    ("phone_type", _S(r"phone (?:device )?type")),
    ("phone_country", _S(r"(?:country|phone) (?:phone )?code")),
    ("phone_extension", _S(r"\bextension\b")),
    ("phone", _S(r"\bphone\b|\bmobile\b|\bcell\b|telephone|contact number")),
    ("linkedin", _S(r"linked ?in")),
    ("github", _S(r"git ?hub|gitlab")),
    ("portfolio", _S(r"portfolio|personal (?:web)?site|^(?:your )?website|website url|^websites?\b")),
    (
        "other_link",
        _S(
            r"\btwitter\b|^x (?:url|profile|handle)|other (?:website|url|link)|google scholar|facebook|instagram|dribbble|behance|stack ?overflow|kaggle"
        ),
    ),
    (
        "referrer_name",
        _S(r"(?:who|name)\b.{0,30}\brefer|referred by|referral name|were you referred|employee referral"),
    ),
    (
        "referral_source",
        _S(
            r"how (?:did|do) you (?:first )?(?:hear|learn|find|come across)|where did you (?:hear|find|learn)|referral source|\bsource\b$"
        ),
    ),
    ("gpa", _S(r"\bg\.?p\.?a\b|grade point")),
    (
        "graduation",
        _S(
            r"graduat(?:e|ion|ing)\b(?! (?:school|student|program|degree))|(?:degree|program|education)\b.{0,25}\b(?:end|completion|complete)|when (?:do|will) you (?:finish|complete)"
        ),
    ),
    (
        "enrolled",
        _S(
            r"(?:currently|presently|actively)\b.{0,30}\b(?:enrolled|pursuing|student|attending)|returning to (?:school|university|college|your)|are you (?:a|an)\b.{0,20}\bstudent"
        ),
    ),
    (
        "degree_level",
        _S(
            r"(?:highest|level of|current|degree)\b.{0,30}\b(?:education|degree|level|status|type)\b|pursuing\b.{0,20}\bdegree|what degree|^education level"
        ),
    ),
    ("discipline", _S(r"\bmajors?\b|field of study|discipline|area of study|course of study|concentration")),
    ("minor", _S(r"\bminor\b")),
    ("degree", _S(r"^degree\b|^degrees?$")),
    ("school", _S(r"\bschool\b|universit|college|institution")),
    (
        "relocation",
        _S(
            r"relocat|willing to (?:move|work (?:in|from|on))|able to (?:work|commute)\b.{0,40}\b(?:office|onsite|on-site|in[- ]person)|comfortable\b.{0,30}\b(?:commut|onsite|on-site|in[- ]person|office)"
        ),
    ),
    (
        "term",
        _S(
            r"(?:which|what|preferred|desired)\b.{0,30}\b(?:term|season|semester|quarter|cohort)|internship (?:term|season|period)|type of (?:role|position|employment)\b.{0,20}\b(?:seeking|looking|interested)"
        ),
    ),
    (
        "start_date",
        _S(
            r"(?:earliest|available|availability|desired|preferred|anticipated|when)\b.{0,30}\b(?:start|begin|from)|start date|date available|^availability"
        ),
    ),
    ("end_date", _S(r"(?:latest|until|available)\b.{0,20}\bend\b|end date|last day")),
    (
        "compensation",
        _S(
            r"salary|compensation|pay (?:rate|expectation|range)|hourly (?:rate|wage)|expected (?:pay|wage)|desired (?:pay|rate)|remuneration"
        ),
    ),
    ("skill_years", _S(r"(?:how many )?years\b.{0,30}\b(?:experience|using|of|with)")),
    ("street", _S(r"(?:street|mailing|home) address|address (?:line )?1|^address$|^street")),
    ("street2", _S(r"address (?:line )?2|apartment|\bapt\b|\bsuite\b")),
    ("city", _S(r"^(?:current |your |home )?city\b|^town\b")),
    ("state", _S(r"^(?:current |your |home )?(?:state|province|region)\b|state ?/ ?province")),
    ("postal_code", _S(r"\bzip\b|postal|postcode")),
    ("country", _S(r"^(?:current |your |home )?country\b|country of residence|which country")),
    (
        "location",
        _S(
            r"(?:current |your |candidate )?location\b(?! preference)|where (?:are|do) you (?:currently )?(?:located|based|live|reside)|city (?:and|,|&|/) ?(?:state|country)|place of residence"
        ),
    ),
    (
        "current_company",
        _S(r"current (?:company|employer|organi[sz]ation)|^(?:company|employer)$|most recent (?:company|employer)"),
    ),
    ("current_title", _S(r"current (?:job )?(?:title|role|position)|^(?:job )?title$|most recent (?:title|role)")),
    ("full_name", _S(r"^(?:your |full |legal |complete |candidate |applicant )*name\b|full (?:legal )?name")),
]


def sensitive_categories(text: str) -> list[str]:
    return [name for name, pattern in SENSITIVE if pattern.search(text)]


def classify(text: str) -> str | None:
    """Intent for a non-sensitive question, or None when the wording is unfamiliar."""
    for name, pattern in INTENTS:
        if pattern.search(text):
            return name
    return None


_OPEN = re.compile(
    r"\b(why|describe|tell us|explain|share|elaborate|what (?:interests|excites|motivates|makes)|how (?:would|have|do) you|"
    r"give an example|walk us)\b",
    re.I,
)
_SHORT_FACTS = {
    "first_name",
    "last_name",
    "email",
    "phone",
    "city",
    "state",
    "postal_code",
    "country",
    "current_company",
    "current_title",
    "skill_years",
    "previously_applied",
    "graduation",
    "school",
    "discipline",
    "gpa",
    "degree",
    "degree_level",
    "start_date",
    "end_date",
    "street",
    "location",
    "compensation",
    "referral_source",
    "full_name",
    "linkedin",
    "github",
    "portfolio",
    "term",
}


def is_open_ended(question: str, kind: str) -> bool:
    """Long prompts ("Tell us about a project on GitHub") mention profile words without asking for them."""
    words = len(question.split())
    if kind == "textarea":
        return bool(_OPEN.search(question)) or words > 22 or classify(question) not in _SHORT_FACTS
    return (
        words > 9 and bool(_OPEN.search(question)) and not re.search(r"how do you (?:hear|find|learn)", question, re.I)
    )
