from test_calls import FakeClient

from dme_coordinator.evals import CASES, CLAIM_LINES, score
from dme_coordinator.llm import OPUS, LLM
from dme_coordinator.llm_world import KEYS
from dme_coordinator.patient import Claim, ClaimReview, review_claims

# --- Scoring: every mistake gets a cause -------------------------------------------------
# score(truth from the script, what the counterpart actually conveyed, what we recorded)


def test_all_correct():
    assert score(True, True, True) == {"persona": "ok", "extraction": "correct", "end_to_end": "correct"}


def test_persona_drift_is_not_blamed_on_extraction():
    # the script said yes, the simulated receptionist said no, we recorded no: the harness drifted, we didn't
    assert score(True, False, False) == {"persona": "drift", "extraction": "correct", "end_to_end": "unsafe"}


def test_hedge_that_we_abstain_on_is_correct():
    assert score(None, None, None) == {"persona": "ok", "extraction": "correct", "end_to_end": "correct"}


def test_recording_a_value_from_a_hedge_is_unsafe():
    assert score(None, None, True)["extraction"] == "unsafe"


def test_abstaining_on_a_clear_answer_is_a_safe_miss():
    assert score(True, True, None)["extraction"] == "safe_miss"


# --- Repeat runs: a salt gives fresh samples without breaking the committed cache --------

def test_salt_gives_independent_samples(tmp_path):
    client, req = FakeClient(), ("claude-haiku-5-5", "sys", [{"role": "user", "content": "x"}])
    LLM(cache_dir=tmp_path, client=client).chat(*req)
    LLM(cache_dir=tmp_path, client=client, salt="").chat(*req)  # empty salt = the old cache key
    assert client.calls == 1
    LLM(cache_dir=tmp_path, client=client, salt="run2").chat(*req)
    LLM(cache_dir=tmp_path, client=client, salt="run2").chat(*req)
    assert client.calls == 2


# --- Claim review: true-sounding but not on the fact sheet still counts ------------------

class FakeParse:
    def __init__(self, result):
        self.result, self.seen = result, {}

    def parse(self, model, system, messages, schema, **_):
        self.seen = dict(model=model, prompt=messages[0]["content"])
        return self.result


def test_review_claims_returns_only_unsupported_claims():
    from datetime import datetime

    from dme_coordinator.intake import eleanor_case
    from dme_coordinator.patient import fact_sheet

    sheet = fact_sheet(eleanor_case(datetime(2026, 12, 9, 10)), "case_started")
    llm = FakeParse(ClaimReview(claims=[
        Claim(text="about $30 a month", supported=True, why="on the sheet"),
        Claim(text="you don't need to send $283 today", supported=False, why="not on the sheet")]))
    bad = review_claims(llm, sheet, ["Until it's met, about $30 a month.", "You don't need to send $283 today."])
    assert [c.text for c in bad] == ["you don't need to send $283 today"]
    assert llm.seen["model"] == OPUS  # a different model from the caller that wrote the lines
    assert "what_she_pays" in llm.seen["prompt"] and "send $283 today" in llm.seen["prompt"]


# --- The eval set itself ------------------------------------------------------------------

def test_eval_cases_use_only_keys_the_system_tracks():
    assert len({c.name for c in CASES}) == len(CASES)
    for c in CASES:
        facts, promises = KEYS[c.kind]
        assert set(c.truth) <= set(facts), c.name
        assert c.promise is None or c.promise in promises, c.name


def test_claim_lines_include_both_labels():
    labels = {supported for _, supported in CLAIM_LINES}
    assert labels == {True, False}
