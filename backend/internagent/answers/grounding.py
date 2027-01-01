"""Checks generated prose against the applicant's verified facts before it may be used."""

from __future__ import annotations

import re

from internagent.profile.facts import tokens

_CLAIM = re.compile(r"\b(i|i've|i'm|i'd|my|me|we)\b", re.I)
_ASPIRATION = re.compile(
    r"\b(want|hope|look(?:ing)? forward|eager|excited|interest(?:ed|s|ing)?|drawn|learn|would|like|appeals?|admire|contribute|"
    r"apply(?:ing)?|join(?:ing)?|your|you)\b",
    re.I,
)
_EXPERIENCE = re.compile(
    r"\b(i|we|i've)\b.{0,25}\b(have|built|used|developed|led|created|designed|worked|implemented|wrote|managed|improved|"
    r"reduced|increased|deployed|trained|proficient|experienced|familiar|know|am (?:skilled|fluent))\b|"
    r"\bmy (?:experience|background|work|skills?|time|expertise)\b",
    re.I,
)
_TOKEN = re.compile(r"[A-Za-z0-9][\w+#./%-]*[\w+#%]|[A-Za-z0-9]")
_COMMON = set(
    "i i've i'm i'd i'll a an the my in on at as and but or so to for with from by of this that these those it is was "
    "during while when where after before through both each every another additionally furthermore moreover what why how "
    "dear sincerely regards hiring team manager hello thank thanks best working building using having being beyond since "
    "january february march april may june july august september october november december monday friday summer fall "
    "spring winter english internship intern company role position".split()
)
_CLICHES = [
    "i am writing to express",
    "i'm writing to express",
    "esteemed",
    "delve",
    "passionate about leveraging",
    "synergy",
    "in today's fast-paced",
    "aligns perfectly",
    "perfect fit",
    "thrilled to apply",
    "excited to apply",
    "unique opportunity",
    "cutting-edge",
    "proven track record",
    "hit the ground running",
    "testament to",
    "i am confident that my",
    "dynamic environment",
    "results-driven",
    "honed my skills",
    "deeply resonates",
    "keen interest",
    "valuable asset",
]


def _bag(text: str) -> str:
    return " " + " ".join(re.sub(r"[^a-z0-9+#.%]+", " ", text.lower().replace("’", "'").replace("'", "")).split()) + " "


def _in(token: str, bag: str) -> bool:
    t = _bag(token).strip().rstrip(".")
    if not t:
        return True
    return f" {t} " in bag or f" {t}." in bag or (t.endswith("s") and f" {t[:-1]} " in bag) or f" {t}s " in bag


def ungrounded(answer: str, facts: str, context: str = "") -> list[str]:
    """Numbers and names in `answer` that the facts do not support.

    `facts` holds one fact per line. A figure must come from a fact about the same thing as the sentence,
    so a real date from one job cannot be attached to another project. A name found only in the posting may
    be mentioned ("your work on Kafka") but not claimed ("I have used Kafka").
    """
    facts_bag, context_bag = _bag(facts), _bag(context)
    fact_words = [(_bag(line), set(tokens(line))) for line in facts.splitlines() if line.strip()]
    problems: list[str] = []
    for sentence in re.split(r"(?<=[.!?])\s+|\n+", answer.replace("’", "'")):
        aspirational = _ASPIRATION.search(sentence)
        experience = _EXPERIENCE.search(sentence)
        strict = bool(_CLAIM.search(sentence) and experience) or not aspirational
        content = {t for t in tokens(sentence) if not re.search(r"\d", t)}
        for i, m in enumerate(_TOKEN.finditer(sentence)):
            tok = m[0].rstrip(".")
            number = bool(re.match(r"[\d$#]", tok))
            named = tok[:1].isupper() and (i > 0 or not tok[1:].islower())
            technical = bool(re.search(r"[+#]|[a-z][A-Z]", tok))
            if not (number or named or technical) or tok.lower() in _COMMON:
                continue
            if number:
                if any(_in(tok, bag) and len(content & words) >= 2 for bag, words in fact_words):
                    continue
            elif _in(tok, facts_bag):
                continue
            if _in(tok, context_bag) and (not strict or (named and not technical and not number and not experience)):
                continue
            problems.append(tok)
    return list(dict.fromkeys(problems))


def writing_problems(text: str, *, max_words: int) -> str | None:
    """Reject the ways small models fail: padding, loops, truncation and language drift."""
    words = text.split()
    if len(words) > max_words:
        return f"the text has {len(words)} words; use at most {max_words}"
    sentences = [s.strip().lower() for s in re.split(r"(?<=[.!?])\s+|\n+", text) if s.strip()]
    if len(sentences) != len(set(sentences)):
        return "a sentence is repeated"
    if len(words) > 12 and text.rstrip()[-1:] not in ".!?)\"'":
        return "the text is cut off; finish the last sentence"
    if re.search(r"[\u3040-\u30ff\u3400-\u9fff\uac00-\ud7af]", text):
        return "write in English only"
    if found := cliches(text):
        return f"rewrite without these phrases: {', '.join(found)}"
    return None


def cliches(text: str) -> list[str]:
    low = text.lower().replace("’", "'")
    return [c for c in _CLICHES if c in low]
