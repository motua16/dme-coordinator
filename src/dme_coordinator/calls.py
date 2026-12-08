"""Phone calls as text: a conversation loop, extraction, and the evidence check.

Where the LLM sits, and where it stops:
  converse()  Claude speaks for us; another model plays the person we called.
  extract()   Claude reads the transcript and proposes facts and promises.
  verify()    CODE decides what is kept: known keys only, evidence that appears
              verbatim in the other party's own words, deadlines parsed by code.
"""

import re
from datetime import datetime, timedelta

from pydantic import BaseModel

from .llm import HAIKU, SONNET
from .world import Promised, Said

END = "[END CALL]"
Transcript = list[tuple[str, str]]  # ("caller" | "callee", text)


# --- The conversation -----------------------------------------------------------------

def _clean(text: str) -> str:
    return text.replace(END, "").strip().strip('"').strip()


def converse(llm, caller_system: str, callee_system: str, max_turns: int = 8,
             caller_model: str = SONNET, callee_model: str = HAIKU, opening: str | None = None) -> Transcript:
    """The callee picks up first; the caller ends the call by writing END.
    `opening`, if given, is the caller's first line word for word (an already-checked draft)."""
    t: Transcript = []

    def callee_says() -> None:
        msgs = [{"role": "user", "content": "(The phone rings. You pick up.)"}]
        for who, text in t:
            msgs.append({"role": "assistant" if who == "callee" else "user", "content": text})
        t.append(("callee", _clean(llm.chat(model=callee_model, system=callee_system, messages=msgs))))

    callee_says()
    for turn in range(max_turns):
        msgs = [{"role": "user" if who == "callee" else "assistant", "content": text} for who, text in t]
        raw = opening if (turn == 0 and opening) else llm.chat(model=caller_model, system=caller_system, messages=msgs)
        t.append(("caller", _clean(raw)))
        if END in raw:
            break
        callee_says()
    return t


def render(t: Transcript, caller: str = "US", callee: str = "THEM") -> str:
    return "\n".join(f"{caller if who == 'caller' else callee}: {text}" for who, text in t)


# --- Extraction (LLM) -------------------------------------------------------------------

class ExtractedFact(BaseModel):
    key: str
    value: bool
    evidence: str


class ExtractedPromise(BaseModel):
    what: str
    fulfilled_by: str
    due_phrase: str  # their exact words about timing, e.g. "by Tuesday"
    evidence: str


class Extraction(BaseModel):
    facts: list[ExtractedFact]
    promises: list[ExtractedPromise]


EXTRACT_SYSTEM = """You read a phone call transcript and report only what THEM clearly said.

Facts: for each fact key listed, report it only if THEM clearly answered it. value is true or false.
evidence must be copied word for word from a single THEM line (a phrase of a few words is fine).
If THEM did not clearly answer, leave the fact out. Never use US lines as evidence.

Promises: commitments THEM made to do something later (call back, send a document, deliver).
fulfilled_by must be one of the promise keys listed. due_phrase is THEM's exact words about when
(e.g. "by tomorrow", "this afternoon", "Tuesday"); evidence is copied word for word from a THEM line.
Do not report promises US made."""


def extract(llm, t: Transcript, fact_keys: dict[str, str], promise_keys: dict[str, str]) -> Extraction:
    keys = "\n".join(f"- {k}: {d}" for k, d in fact_keys.items())
    pkeys = "\n".join(f"- {k}: {d}" for k, d in promise_keys.items()) or "(none)"
    prompt = f"Fact keys:\n{keys}\n\nPromise keys:\n{pkeys}\n\nTranscript:\n{render(t)}"
    return llm.parse(model=SONNET, system=EXTRACT_SYSTEM, messages=[{"role": "user", "content": prompt}],
                     schema=Extraction)


# --- Verification (code) ----------------------------------------------------------------

def _norm(s: str) -> str:
    return " ".join(re.findall(r"[a-z0-9']+", s.lower().replace("’", "'")))


def _said_by_callee(evidence: str, t: Transcript) -> bool:
    e = _norm(evidence)
    return bool(e) and any(e in _norm(text) for who, text in t if who == "callee")


def verify(ex: Extraction, t: Transcript, fact_keys: dict[str, str], promise_keys: dict[str, str],
           now: datetime) -> tuple[list[Said], list[Promised], list[str]]:
    said, promised, rejected = [], [], []
    for f in ex.facts:
        if f.key not in fact_keys:
            rejected.append(f"fact {f.key}: unknown key")
        elif not _said_by_callee(f.evidence, t):
            rejected.append(f"fact {f.key}={f.value}: evidence not found in their words: {f.evidence!r}")
        else:
            said.append(Said(key=f.key, value=f.value, evidence=f.evidence))
    for p in ex.promises:
        if p.fulfilled_by not in promise_keys:
            rejected.append(f"promise {p.fulfilled_by}: not a promise we track on this call")
        elif not _said_by_callee(p.evidence, t):
            rejected.append(f"promise {p.fulfilled_by}: evidence not found in their words: {p.evidence!r}")
        else:
            days = None if _hedged(p.evidence) else business_days_until(p.due_phrase, now)
            if days is None:
                rejected.append(f"promise {p.fulfilled_by}: vague timing {p.due_phrase!r}; not tracked as a dated promise")
            else:
                promised.append(Promised(what=p.what, fulfilled_by=p.fulfilled_by, due_business_days=days))
    return said, promised, rejected


# --- Deadlines: words -> business days, in code ------------------------------------------

_WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
_NUMBERS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "a couple": 2, "a few": 3}


_HEDGE = re.compile(r"\b(maybe|might|probably|hopefully|possibly|perhaps|not sure|no idea|i think|i guess|try to)\b")


def _hedged(text: str) -> bool:
    """'Maybe sometime next week?' names a time but commits to nothing (found by the eval)."""
    return bool(_HEDGE.search(text.lower().replace("’", "'")))


def business_days_until(phrase: str, now: datetime) -> int | None:
    p = phrase.lower()
    if _hedged(p):
        return None
    if any(w in p for w in ("today", "this afternoon", "this morning", "end of day", "tonight", "hour")):
        return 0
    if "tomorrow" in p:
        return 1
    for i, day in enumerate(_WEEKDAYS):
        if day in p:
            ahead = (i - now.weekday()) % 7 or 7  # the next one, never today
            target = now.date() + timedelta(days=ahead)
            return sum(1 for k in range(1, ahead + 1)
                       if (now.date() + timedelta(days=k)).weekday() < 5 and now.date() + timedelta(days=k) <= target)
    if "next week" in p:
        return 5
    m = re.search(r"(\d+|one|two|three|four|five|a couple|a few)\s+(?:of\s+)?(?:business\s+|working\s+)?days?", p)
    if m:
        return int(m.group(1)) if m.group(1).isdigit() else _NUMBERS[m.group(1)]
    return None
