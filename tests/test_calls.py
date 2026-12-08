"""The deterministic parts of the LLM layer: evidence check, date phrases, the
conversation loop, the cache. A fake LLM stands in for Claude, so no API calls."""

from datetime import datetime

import pytest

from dme_coordinator.calls import (
    END,
    Extraction,
    ExtractedFact,
    ExtractedPromise,
    business_days_until,
    converse,
    verify,
)
from dme_coordinator.llm import LLM, CacheMiss, LLMRefused

FRI_10 = datetime(2026, 12, 18, 10, 0)
TRANSCRIPT = [
    ("callee", "Lincoln Park DME, this is Dana."),
    ("caller", "Hi, do you accept Medicare assignment for every rental month?"),
    ("callee", "Yes, we accept assignment. We can deliver Tuesday!"),
]
FACT_KEYS = {"accepts_assignment": "...", "delivery_scheduled": "..."}
PROMISE_KEYS = {"delivered": "..."}


def fact(key, value, evidence):
    return ExtractedFact(key=key, value=value, evidence=evidence)


# --- Evidence check: a fact survives only if the other party actually said it ----------

def test_fact_with_evidence_in_callee_line_is_kept():
    said, _, rejected = verify(Extraction(facts=[fact("accepts_assignment", True, "we accept assignment")],
                                          promises=[]), TRANSCRIPT, FACT_KEYS, PROMISE_KEYS, FRI_10)
    assert [(s.key, s.value) for s in said] == [("accepts_assignment", True)]
    assert rejected == []


def test_evidence_matching_ignores_case_and_punctuation():
    said, _, _ = verify(Extraction(facts=[fact("accepts_assignment", True, "YES we accept assignment")],
                                   promises=[]), TRANSCRIPT, FACT_KEYS, PROMISE_KEYS, FRI_10)
    assert len(said) == 1


def test_evidence_only_in_callers_words_is_rejected():
    # The caller asked "do you accept assignment?" - that is not the supplier saying yes.
    ex = Extraction(facts=[fact("accepts_assignment", True, "accept Medicare assignment for every rental month")],
                    promises=[])
    said, _, rejected = verify(ex, TRANSCRIPT, FACT_KEYS, PROMISE_KEYS, FRI_10)
    assert said == [] and len(rejected) == 1


def test_invented_evidence_is_rejected():
    ex = Extraction(facts=[fact("delivery_scheduled", True, "we will deliver Monday morning")], promises=[])
    said, _, rejected = verify(ex, TRANSCRIPT, FACT_KEYS, PROMISE_KEYS, FRI_10)
    assert said == [] and "not found" in rejected[0]


def test_unknown_fact_key_is_rejected():
    ex = Extraction(facts=[fact("loves_wheelchairs", True, "we accept assignment")], promises=[])
    said, _, rejected = verify(ex, TRANSCRIPT, FACT_KEYS, PROMISE_KEYS, FRI_10)
    assert said == [] and "unknown key" in rejected[0]


def test_promise_is_kept_with_parsed_deadline():
    ex = Extraction(facts=[], promises=[ExtractedPromise(what="deliver the wheelchair", fulfilled_by="delivered",
                                                         due_phrase="Tuesday", evidence="We can deliver Tuesday")])
    _, promised, rejected = verify(ex, TRANSCRIPT, FACT_KEYS, PROMISE_KEYS, FRI_10)
    assert rejected == []
    assert [(p.fulfilled_by, p.due_business_days) for p in promised] == [("delivered", 2)]


def test_promise_for_a_key_not_allowed_here_is_rejected():
    ex = Extraction(facts=[], promises=[ExtractedPromise(what="x", fulfilled_by="order_received",
                                                         due_phrase="Tuesday", evidence="We can deliver Tuesday")])
    _, promised, rejected = verify(ex, TRANSCRIPT, FACT_KEYS, PROMISE_KEYS, FRI_10)
    assert promised == [] and len(rejected) == 1


# --- Date phrases -> business days, in code -------------------------------------------

@pytest.mark.parametrize("phrase,days", [
    ("by end of day", 0), ("this afternoon", 0), ("today", 0),
    ("tomorrow", 1), ("by tomorrow morning", 1),
    ("Tuesday", 2), ("next Monday", 1), ("on Friday", 5),  # from a Friday
    ("within two business days", 2), ("in 3 days", 3), ("next week", 5),
])
def test_due_phrases(phrase, days):
    assert business_days_until(phrase, FRI_10) == days


def test_vague_phrase_is_none():
    assert business_days_until("soon", FRI_10) is None


# --- The conversation loop ----------------------------------------------------------

class FakeLLM:
    """Plays both sides from fixed lists of lines."""

    def __init__(self, caller_lines, callee_lines):
        self.caller, self.callee = list(caller_lines), list(callee_lines)
        self.systems = []

    def chat(self, model, system, messages, **_):
        self.systems.append(system)
        return (self.caller if system == "CALLER" else self.callee).pop(0)


def test_callee_answers_first_and_call_ends_on_marker():
    llm = FakeLLM(caller_lines=["Hi, is this Lincoln Park DME?", f"Great, thanks! {END}"],
                  callee_lines=['"Lincoln Park DME."', "Yes it is.", "never used"])
    t = converse(llm, caller_system="CALLER", callee_system="CALLEE")
    assert t == [("callee", "Lincoln Park DME."), ("caller", "Hi, is this Lincoln Park DME?"),
                 ("callee", "Yes it is."), ("caller", "Great, thanks!")]


def test_conversation_stops_at_max_turns():
    llm = FakeLLM(caller_lines=["hello?"] * 10, callee_lines=["what?"] * 11)
    t = converse(llm, caller_system="CALLER", callee_system="CALLEE", max_turns=3)
    assert [who for who, _ in t].count("caller") == 3


# --- The cache: record once, replay for free -----------------------------------------

class _Block:
    def __init__(self, text):
        self.type, self.text = "text", text


class _Usage:
    input_tokens, output_tokens = 100, 20


class _Resp:
    def __init__(self, text, stop="end_turn"):
        self.content, self.stop_reason, self.usage, self.model = [_Block(text)], stop, _Usage(), "m"


class FakeClient:
    def __init__(self, stop="end_turn"):
        self.calls, self.stop = 0, stop
        outer = self

        class _Messages:
            def create(self, **kw):
                outer.calls += 1
                return _Resp("hi there", outer.stop)

        self.messages = _Messages()
        self.beta = type("B", (), {"messages": _Messages()})()


def test_second_identical_request_is_served_from_cache(tmp_path):
    client = FakeClient()
    llm = LLM(cache_dir=tmp_path, client=client)
    a = llm.chat("claude-haiku-5-5", "sys", [{"role": "user", "content": "x"}])
    b = llm.chat("claude-haiku-5-5", "sys", [{"role": "user", "content": "x"}])
    assert a == b == "hi there"
    assert client.calls == 1
    assert llm.usage["claude-haiku-5-5"]["cached"] == 1


def test_replay_mode_never_calls_the_api(tmp_path):
    LLM(cache_dir=tmp_path, client=FakeClient()).chat("claude-haiku-5-5", "sys", [{"role": "user", "content": "x"}])
    replay = LLM(cache_dir=tmp_path, mode="replay", client=None)
    assert replay.chat("claude-haiku-5-5", "sys", [{"role": "user", "content": "x"}]) == "hi there"
    with pytest.raises(CacheMiss):
        replay.chat("claude-haiku-5-5", "sys", [{"role": "user", "content": "something new"}])


def test_refusal_raises_instead_of_returning_text(tmp_path):
    llm = LLM(cache_dir=tmp_path, client=FakeClient(stop="refusal"))
    with pytest.raises(LLMRefused):
        llm.chat("claude-haiku-5-5", "sys", [{"role": "user", "content": "x"}])


# --- Found by the eval: a hedge about timing is not a commitment ----------------------------

def test_hedged_timing_is_not_a_dated_promise():
    from dme_coordinator.calls import Extraction, ExtractedPromise
    now = datetime(2026, 12, 9, 10)
    t = [("callee", "I'm not sure when they'll be back, maybe sometime next week?")]
    ex = Extraction(facts=[], promises=[ExtractedPromise(
        what="billing calls back", fulfilled_by="accepts_assignment", due_phrase="next week",
        evidence="maybe sometime next week")])
    said, promised, rejected = verify(ex, t, {}, {"accepts_assignment": "call back"}, now)
    assert promised == [] and "vague timing" in rejected[0]
    assert business_days_until("probably tomorrow", now) is None
    assert business_days_until("by tomorrow", now) == 1


def test_identical_requests_in_parallel_call_the_api_once(tmp_path):
    # found when replaying the eval: two threads asked the same thing, got different answers,
    # and the second write replaced the first, so one conversation could no longer be replayed
    import threading
    import time

    class SlowClient(FakeClient):
        def __init__(self):
            super().__init__()
            outer = self

            class _Messages:
                def create(self, **kw):
                    outer.calls += 1
                    n = outer.calls
                    time.sleep(0.05)
                    return _Resp(f"answer {n}")

            self.messages = _Messages()

    client = SlowClient()
    llm = LLM(cache_dir=tmp_path, client=client)
    out = []
    threads = [threading.Thread(target=lambda: out.append(
        llm.chat("claude-haiku-5-5", "sys", [{"role": "user", "content": "x"}]))) for _ in range(4)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert client.calls == 1 and len(set(out)) == 1
