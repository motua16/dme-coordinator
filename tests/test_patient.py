"""Patient communication: fact sheet, number check, draft-with-fallback, escalations."""

from datetime import date, datetime, timedelta

import pytest

from dme_coordinator.calls import converse
from dme_coordinator.commitments import promise
from dme_coordinator.engine import patient_message, run
from dme_coordinator.intake import CARE_TEAM_PHONE, eleanor_case
from dme_coordinator.patient import check_draft, check_statement, draft_message, fact_sheet
from dme_coordinator.scenario import ScriptedWorld, answer, yes_to_all
from dme_coordinator.world import Outcome, Promised

T0 = datetime(2026, 12, 8, 21, 0)
LINCOLN = "supplier:lincoln-park-dme-services"


@pytest.fixture
def case():
    c = eleanor_case(now=T0)
    c.now = datetime(2026, 12, 18, 10, 0)
    c.learn("case", "selected_supplier", LINCOLN, source="system")
    return c


def schedule_delivery(case):
    case.learn(LINCOLN, "delivery_scheduled", True, source="call:1")
    promise(case, LINCOLN, "deliver", "delivered", due=datetime(2026, 12, 22, 17, 0))


# --- Fact sheet: the only numbers the AI may say ---------------------------------------

def test_fact_sheet_cost_when_deductible_unknown(case):
    s = fact_sheet(case, "supplier_found")
    assert s.supplier == "Lincoln Park DME Services"
    assert s.deductible == 283 and s.share_after_deductible == 6.0
    assert (s.first_month_low, s.first_month_high) == (6.0, 30.0)
    assert s.deductible_met is None


def test_fact_sheet_has_delivery_date_once_scheduled(case):
    schedule_delivery(case)
    assert fact_sheet(case, "delivery_scheduled").delivery_date == date(2026, 12, 22)


# --- The number check ------------------------------------------------------------------

def test_amounts_on_the_sheet_pass(case):
    s = fact_sheet(case, "supplier_found")
    assert check_statement("You'd pay $6 a month, or $30.00 until your $283 deductible is met (20%).", s) == []


def test_amount_not_on_the_sheet_is_flagged(case):
    s = fact_sheet(case, "supplier_found")
    assert check_statement("Your share is $28 a month.", s) == ["amount $28.00 is not on the fact sheet"]


def test_wrong_percent_phone_and_date_are_flagged(case):
    schedule_delivery(case)
    s = fact_sheet(case, "delivery_scheduled")
    problems = check_statement("You pay 80%. Call (312) 555-9999. Delivery is December 23.", s)
    assert len(problems) == 3


def test_our_phone_number_and_the_real_date_pass(case):
    schedule_delivery(case)
    s = fact_sheet(case, "delivery_scheduled")
    assert check_statement(f"Delivery is December 22nd. Call us at {CARE_TEAM_PHONE}.", s) == []


def test_draft_must_contain_what_this_call_is_for(case):
    schedule_delivery(case)
    s = fact_sheet(case, "delivery_scheduled")
    assert check_draft("Hi Eleanor, good news about your wheelchair!", s)  # no date, no question
    assert check_draft("Hi Eleanor, it arrives December 22. Will someone be home?", s) == []


@pytest.mark.parametrize("milestone", ["case_started", "supplier_found", "delivery_scheduled", "delivered"])
def test_the_template_fallback_always_passes_the_check(case, milestone):
    schedule_delivery(case)
    assert check_draft(patient_message(case, milestone), fact_sheet(case, milestone)) == []


# --- Draft with retry, then fallback --------------------------------------------------

class DraftLLM:
    def __init__(self, drafts):
        self.drafts = list(drafts)

    def chat(self, **_):
        return self.drafts.pop(0)


def test_good_draft_on_retry_is_used(case):
    llm = DraftLLM(["You'll pay $99.", "Lincoln Park DME Services has your chair. You pay $6 a month after your deductible."])
    text, notes = draft_message(llm, fact_sheet(case, "supplier_found"), fallback="TEMPLATE")
    assert text.startswith("Lincoln Park DME Services")
    assert len(notes) == 1 and "$99" in notes[0]


def test_two_bad_drafts_fall_back_to_the_template(case):
    llm = DraftLLM(["You'll pay $99.", "You'll pay $98."])
    text, notes = draft_message(llm, fact_sheet(case, "supplier_found"), fallback="TEMPLATE")
    assert text == "TEMPLATE"
    assert "template" in notes[-1]


# --- The checked draft is said word for word ----------------------------------------

class TwoSidedLLM:
    def __init__(self):
        self.caller = ["Anything else? [END CALL]"]

    def chat(self, system, **_):
        return self.caller.pop(0) if system == "CALLER" else "Hello?"


def test_opening_line_is_spoken_verbatim():
    t = converse(TwoSidedLLM(), caller_system="CALLER", callee_system="CALLEE", opening="EXACT CHECKED TEXT")
    assert t[1] == ("caller", "EXACT CHECKED TEXT")


# --- Escalations from the patient side ------------------------------------------------

ORDER = Promised(what="send order", fulfilled_by="order_received", due_business_days=2)


def run_with_patient(patient_answers):
    case = eleanor_case(now=T0)
    world = ScriptedWorld(suppliers={"supplier:northside-careplus-equipment": [answer(said=yes_to_all())]},
                          pcp=[answer(said={"coverage_criteria_documented": True}, promised=[ORDER])],
                          patient=patient_answers)
    run(case, world, until=T0 + timedelta(days=3))
    return case


# Changed (stated reason): by a business decision these escalations queue a human task and the
# case keeps going, so the run can produce later escalations too; check the first one and that it didn't stop.

def _first_task(case):
    first = case.escalations[0]
    assert first.blocking is False
    return first.rule


def test_patient_asking_for_a_person_queues_a_task():
    case = run_with_patient([answer(said={"wants_human": True})])
    assert _first_task(case) == "OPS.patient_requested_human"


def test_patient_still_confused_about_cost_queues_a_task():
    case = run_with_patient([answer(), answer(said={"understands_cost": False})])
    assert _first_task(case) == "OPS.patient_confused_about_cost"


def test_wrong_number_said_to_patient_queues_a_task():
    bad = answer()
    bad.outcome = Outcome(reached=True, flags=["amount $99.00 is not on the fact sheet"])
    case = run_with_patient([bad])
    assert _first_task(case) == "OPS.unverified_statement"


# --- Found in the live patient run ------------------------------------------------------

from dme_coordinator.engine import execute, next_actions  # noqa: E402


def delivered_state(case, received):
    case.now = datetime(2026, 12, 22, 14, 10)
    case.learn(LINCOLN, "delivered", True, source="delivery_report:1")
    case.learn("case", "claim_ok", True, source="rules")
    case.learn("pcp", "order_valid", True, source="rules")  # a delivered case has a valid order
    case.learn(LINCOLN, "order_sent", True, source="system")
    for m in ("case_started", "supplier_found", "delivery_scheduled", "delivered"):
        case.learn("patient", f"told_{m}", True if m == "case_started" else LINCOLN, source="call")
    if received is not None:
        case.learn("patient", "received_equipment", received, source="call:9")


def test_patient_saying_it_never_arrived_disputes_the_delivery(case):
    delivered_state(case, received=False)
    acts = next_actions(case)
    assert [(a.name, a.rule) for a in acts] == [("escalate", "OPS.delivery_disputed")]


def test_case_closes_when_patient_confirms_or_does_not_dispute(case):
    delivered_state(case, received=True)
    assert [a.name for a in next_actions(case)] == ["close_case"]


def test_what_she_pays_is_right_when_deductible_is_unknown(case):
    text = fact_sheet(case, "supplier_found").what_she_pays
    # Must not claim $6/month after the first month unconditionally (live run said exactly that).
    assert "until" in text.lower() and "$30.00" in text and "$6.00" in text
    assert check_statement(text, fact_sheet(case, "supplier_found")) == []


def test_what_she_pays_when_deductible_not_met(case):
    case.learn("patient", "deductible_met", False, source="call:2")
    text = fact_sheet(case, "supplier_found").what_she_pays
    assert "until" in text.lower() and "$30.00" in text


def test_fact_sheet_names_the_equipment():
    # found by the claim judge: the sheet never said "wheelchair", so the caller said "the equipment"
    case = eleanor_case(datetime(2026, 12, 9, 10))
    assert fact_sheet(case, "case_started").equipment == "standard manual wheelchair"



# --- Decision: patient-side escalations queue a task; coordination continues ----------------

def test_patient_question_is_queued_once_and_work_continues():
    case = eleanor_case(datetime(2026, 12, 9, 10))
    case.learn("patient", "wants_human", True, source="call:1")
    acts = next_actions(case)
    task = next(a for a in acts if a.name == "escalate")
    assert task.rule == "OPS.patient_requested_human"
    assert any(a.name != "escalate" for a in acts)  # the doctor/supplier work is planned in the same step
    execute(case, None, task)
    assert case.status == "open"
    assert "escalate" not in [a.name for a in next_actions(case)]  # one task, not one per step


def test_a_question_on_a_later_call_gets_its_own_task():
    # Claude run, Fri 15:40: she asked "will someone need to be home?" and the caller passed it on, but
    # one task per case meant it was folded into Wednesday's task and nothing tracked it
    case = eleanor_case(datetime(2026, 12, 9, 10))
    case.learn("patient", "wants_human", True, source="call:6")
    execute(case, None, next(a for a in next_actions(case) if a.name == "escalate"))
    case.learn("patient", "wants_human", True, source="call:19")
    tasks = [a for a in next_actions(case) if a.name == "escalate"]
    assert [a.rule for a in tasks] == ["OPS.patient_requested_human"]
    execute(case, None, tasks[0])
    assert [e.context.get("source") for e in case.open_tasks] == ["call:6", "call:19"]  # each names its call


def test_blocking_escalations_still_stop_the_case():
    case = eleanor_case(datetime(2026, 12, 9, 10))
    case.escalate("chart lacks coverage criteria", "R2")
    assert case.status == "needs_human" and case.escalations[0].blocking is True


def test_case_is_not_marked_done_while_a_human_task_is_open(case):
    delivered_state(case, received=True)
    case.escalate("patient asked for a person", "OPS.patient_requested_human", blocking=False)
    acts = next_actions(case)
    assert [(a.name, a.rule) for a in acts] == [("escalate", "OPS.human_tasks_open")]


def test_a_task_found_at_close_out_is_still_queued(case):
    # live demo: in the delivered call she said she didn't follow the numbers, and the close-out step
    # returned early, so the confused-about-cost task was dropped
    delivered_state(case, received=True)
    case.escalate("patient asked for a person", "OPS.patient_requested_human", blocking=False)
    case.learn("patient", "understands_cost", False, source="call:9")
    rules = [a.rule for a in next_actions(case) if a.name == "escalate"]
    assert rules == ["OPS.patient_confused_about_cost", "OPS.human_tasks_open"]


def test_simulated_patient_speaks_words_not_stage_directions():
    # harness: the Haiku patient sometimes answered only "*Picks up the phone.*"
    from dme_coordinator.llm_world import PERSONAS
    assert "stage directions" in PERSONAS["patient"][2]
