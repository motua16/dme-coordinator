from datetime import datetime, timedelta

from dme_coordinator.clock import is_business_hours
from dme_coordinator.engine import next_actions, run
from dme_coordinator.intake import eleanor_case
from dme_coordinator.scenario import (
    VALID_ORDER,
    ScriptedWorld,
    answer,
    eleanor_world,
    fax,
    no_answer,
    yes_to_all,
)
from dme_coordinator.world import Promised

T0 = datetime(2026, 12, 8, 21, 0)  # Tuesday 9pm: the case arrives, the advocate is asleep
UNTIL = T0 + timedelta(days=30)

NORTHSIDE = "supplier:northside-careplus-equipment"
PRAIRIE = "supplier:prairie-state-medical-supply"
LINCOLN = "supplier:lincoln-park-dme-services"

ORDER_PROMISE = Promised(what="send the signed written order", fulfilled_by="order_received", due_business_days=2)


def friendly_pcp():
    return answer(said={"coverage_criteria_documented": True, "order_request_received": True},
                  promised=[ORDER_PROMISE])


def all_suppliers_say(said):
    case = eleanor_case(now=T0)
    return {f"supplier:{s.id}": [answer(said=said)] for s in case.suppliers}


def patient_always_answers():
    return [answer(said={"delivery_window_confirmed": True}) for _ in range(10)]


# --- The demo story -----------------------------------------------------------------

def test_eleanor_case_runs_to_delivery_without_a_human():
    case = eleanor_case(now=T0)
    run(case, eleanor_world(), until=UNTIL)

    assert case.status == "done", [e.reason for e in case.escalations]
    assert case.escalations == []
    assert case.fact("case", "selected_supplier") == LINCOLN
    assert case.fact(LINCOLN, "delivered") is True
    assert case.fact("case", "claim_ok") is True
    # Failure mode 1: enrolled but not taking new patients.
    assert case.fact(NORTHSIDE, "taking_new_medicare_patients") is False
    # Failure mode 2: said yes, then went silent -> dropped.
    assert case.fact(PRAIRIE, "dropped") == "ghosted"
    # Failure mode 3: the order request fell in a hole -> the PCP was nudged.
    assert any(e.kind == "action" and e.data.get("name") == "nudge_pcp" for e in case.events)
    # Failure mode 4: wrong code on the order -> caught by rule R1.3, correction requested.
    assert any(e.kind == "order_invalid" and "R1.3" in e.data["rules"] for e in case.events)
    corrections = [e for e in case.events if e.kind == "action" and e.data.get("name") == "request_correction"]
    assert len(corrections) == 1  # regression: the bad fax once counted as the corrected order


def test_nobody_is_called_outside_business_hours():
    case = eleanor_case(now=T0)
    run(case, eleanor_world(), until=UNTIL)
    calls = [e for e in case.events if e.kind == "call"]
    assert calls
    assert all(is_business_hours(e.at) for e in calls)
    assert calls[0].at == datetime(2026, 12, 9, 9, 0)  # Wednesday morning


# --- Escalations: the only times a human is needed ------------------------------------

def test_every_supplier_says_no_escalates():
    case = eleanor_case(now=T0)
    world = ScriptedWorld(suppliers=all_suppliers_say({"taking_new_medicare_patients": False}),
                          pcp=[friendly_pcp()], patient=patient_always_answers())
    run(case, world, until=UNTIL)
    assert case.status == "needs_human"
    assert [e.rule for e in case.escalations] == ["OPS.suppliers_exhausted"]


def test_pcp_that_never_sends_the_order_escalates_after_nudges():
    case = eleanor_case(now=T0)
    pcp = [friendly_pcp(), answer(promised=[ORDER_PROMISE]), answer(promised=[ORDER_PROMISE])]
    world = ScriptedWorld(suppliers={NORTHSIDE: [answer(said=yes_to_all())]}, pcp=pcp,
                          patient=patient_always_answers())
    run(case, world, until=UNTIL)
    assert [e.rule for e in case.escalations] == ["OPS.pcp_unresponsive"]
    nudges = [e for e in case.events if e.kind == "action" and e.data.get("name") == "nudge_pcp"]
    assert len(nudges) == 2


def test_pcp_office_that_stops_answering_escalates_instead_of_calling_forever():
    case = eleanor_case(now=T0)
    world = ScriptedWorld(suppliers={NORTHSIDE: [answer(said=yes_to_all())]}, pcp=[],  # never picks up
                          patient=patient_always_answers())
    run(case, world, until=UNTIL)
    assert case.status == "needs_human"
    assert [e.rule for e in case.escalations] == ["OPS.pcp_unreachable"]
    pcp_calls = [e for e in case.events if e.kind == "call" and e.data.get("party") == "pcp"]
    assert len(pcp_calls) == 3


def test_coverage_not_documented_goes_to_a_human():
    case = eleanor_case(now=T0)
    pcp = [answer(said={"coverage_criteria_documented": False}, promised=[ORDER_PROMISE])]
    world = ScriptedWorld(suppliers={}, pcp=pcp, patient=patient_always_answers())
    run(case, world, until=UNTIL)
    assert [e.rule for e in case.escalations] == ["R2"]


def test_supplier_that_never_answers_is_dropped_after_three_tries():
    case = eleanor_case(now=T0)
    world = ScriptedWorld(suppliers={NORTHSIDE: [no_answer(), no_answer(), no_answer()]},
                          pcp=[friendly_pcp()], patient=patient_always_answers())
    run(case, world, until=T0 + timedelta(days=2))
    assert case.fact(NORTHSIDE, "dropped") == "unreachable"
    northside_calls = [e for e in case.events if e.kind == "call" and e.data.get("party") == NORTHSIDE]
    assert len(northside_calls) == 3


def test_patient_unreachable_for_delivery_confirmation_escalates():
    case = eleanor_case(now=T0)
    pcp = [answer(said={"coverage_criteria_documented": True}, promised=[ORDER_PROMISE],
                  later=[fax(timedelta(hours=2), VALID_ORDER)])]
    handoff = answer(said={"delivery_scheduled": True},
                     promised=[Promised(what="deliver the wheelchair", fulfilled_by="delivered",
                                        due_business_days=2)])
    world = ScriptedWorld(
        suppliers={NORTHSIDE: [answer(said=yes_to_all()), handoff]},
        pcp=pcp,
        patient=[answer(), answer()] + [no_answer()] * 10,  # answers early updates, then goes quiet
    )
    run(case, world, until=UNTIL)
    assert [e.rule for e in case.escalations] == ["OPS.patient_unreachable"]


# --- The planner is a pure function of case state -------------------------------------

def test_planner_makes_no_calls_at_night():
    case = eleanor_case(now=T0)
    assert [a for a in next_actions(case) if a.is_call] == []


def test_planner_requests_order_and_starts_supplier_search_in_the_morning():
    case = eleanor_case(now=T0)
    case.now = datetime(2026, 12, 9, 9, 0)
    names = [a.name for a in next_actions(case)]
    assert names[:2] == ["request_order", "call_supplier"]


def test_planner_does_not_re_ask_while_a_promise_is_open():
    case = eleanor_case(now=T0)
    case.now = datetime(2026, 12, 9, 9, 0)
    case.learn("pcp", "order_requested", True, source="call:1")
    from dme_coordinator.commitments import promise
    promise(case, "pcp", "send order", "order_received", due=datetime(2026, 12, 11, 17, 0))
    names = [a.name for a in next_actions(case)]
    assert "request_order" not in names and "nudge_pcp" not in names


# --- Found in the first live run -----------------------------------------------------

def test_delivery_date_without_a_delivery_promise_still_gets_a_deadline():
    # Live run: the supplier booked a day but extraction found no "deliver by" promise,
    # so nothing watched the delivery. A scheduled delivery must always have a deadline.
    case = eleanor_case(now=T0)
    pcp = [answer(said={"coverage_criteria_documented": True}, promised=[ORDER_PROMISE],
                  later=[fax(timedelta(hours=2), VALID_ORDER)])]
    handoff = answer(said={"delivery_scheduled": True})  # a date, but no promise extracted
    world = ScriptedWorld(suppliers={NORTHSIDE: [answer(said=yes_to_all()), handoff]}, pcp=pcp,
                          patient=patient_always_answers())
    run(case, world, until=T0 + timedelta(days=10))
    watch = [c for c in case.commitments if c.party == NORTHSIDE and c.fulfilled_by == "delivered"]
    assert len(watch) == 1 and watch[0].source == "policy"
    assert watch[0].status == "missed"  # and since no delivery came, it was caught


def test_policy_deadlines_are_not_logged_as_their_promise():
    case = eleanor_case(now=T0)
    case.now = datetime(2026, 12, 9, 9, 0)
    from dme_coordinator.commitments import promise
    promise(case, "pcp", "send the order", "order_received", due=datetime(2026, 12, 11, 17, 0), source="policy")
    msg = case.events[-1].msg
    assert "promised" not in msg and "no date given" in msg
