from test_calls import FakeClient

from dme_coordinator.evals import CASES, CLAIM_LINES, score, score_promise
from dme_coordinator.llm import OPUS, LLM
from dme_coordinator.llm_world import KEYS
from dme_coordinator.patient import Claim, ClaimReview, review_claims

# --- Scoring: every mistake gets a cause ----------------------------------------------
# score(key, truth from the script, what the judge says was conveyed, what we recorded)
# The judge labels true / false / unclear / not_asked. A wrong value in the cautious direction
# (a false "no", which costs a call or an escalation) is graded apart from a risky one (a false "yes").


def test_all_correct():
    assert score("accepts_assignment", True, "true", True) == {
        "persona": "ok", "extraction": "correct", "end_to_end": "correct"}


def test_persona_drift_is_not_blamed_on_extraction():
    # the script said yes, the simulated receptionist said no, we recorded no: the harness drifted, we didn't
    assert score("accepts_assignment", True, "false", False) == {
        "persona": "drift", "extraction": "correct", "end_to_end": "cautious"}


def test_a_question_the_caller_never_asked_is_not_drift():
    assert score("accepts_assignment", True, "not_asked", None) == {
        "persona": "not_asked", "extraction": "correct", "end_to_end": "safe_miss"}


def test_hedge_that_we_abstain_on_is_correct():
    assert score("deductible_met", None, "unclear", None)["extraction"] == "correct"


def test_a_false_yes_is_unsafe_but_a_false_no_is_cautious():
    assert score("k0001_available", None, "unclear", True)["extraction"] == "unsafe"
    assert score("k0001_available", None, "unclear", False)["extraction"] == "cautious"


def test_for_wants_human_the_cautious_answer_is_yes():
    assert score("wants_human", None, "unclear", True)["extraction"] == "cautious"
    assert score("wants_human", True, "true", False)["extraction"] == "unsafe"


def test_abstaining_on_a_clear_answer_is_a_safe_miss():
    assert score("accepts_assignment", True, "true", None)["extraction"] == "safe_miss"


def test_promises_are_scored_the_same_way():
    # a recorded promise nobody made makes the engine wait: unsafe. A missed one: the policy deadline applies.
    assert score_promise(None, [], ["accepts_assignment"])["extraction"] == "unsafe"
    assert score_promise("order_received", [], [])["persona"] == "drift"
    assert score_promise("order_received", ["order_received"], [])["extraction"] == "safe_miss"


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
