from datetime import datetime, timedelta

from dme_coordinator.commitments import next_deadline, promise, reconcile
from dme_coordinator.intake import eleanor_case

T0 = datetime(2026, 12, 9, 10, 0)


def new_case():
    return eleanor_case(now=T0)


def test_promise_kept_when_proof_arrives_before_deadline():
    case = new_case()
    c = promise(case, "pcp", "send signed written order", fulfilled_by="order_received",
                due=T0 + timedelta(days=2))
    case.now += timedelta(days=1)
    case.learn("pcp", "order_received", True, source="fax:1")
    assert reconcile(case) == []
    assert c.status == "kept"


def test_supplier_says_yes_then_goes_silent_is_caught_at_deadline():
    case = new_case()
    c = promise(case, "supplier:a", "call back to confirm delivery date",
                fulfilled_by="delivery_confirmed", due=T0 + timedelta(days=1))
    case.now = T0 + timedelta(hours=23)
    assert reconcile(case) == []          # not late yet
    assert c.status == "open"
    case.now = T0 + timedelta(days=1, minutes=1)
    assert reconcile(case) == [c]         # reported once, when it becomes missed
    assert c.status == "missed"
    assert reconcile(case) == []          # not reported again


def test_proof_from_a_different_party_does_not_count():
    case = new_case()
    c = promise(case, "supplier:a", "confirm delivery", fulfilled_by="delivery_confirmed",
                due=T0 + timedelta(days=1))
    case.learn("supplier:b", "delivery_confirmed", True, source="call:9")
    case.now = T0 + timedelta(days=2)
    assert reconcile(case) == [c]


def test_proof_learned_before_the_promise_does_not_count():
    case = new_case()
    case.learn("pcp", "order_received", True, source="fax:old")
    case.now += timedelta(hours=1)
    c = promise(case, "pcp", "send corrected order", fulfilled_by="order_received",
                due=case.now + timedelta(days=1))
    case.now += timedelta(days=2)
    assert reconcile(case) == [c]


def test_proof_from_the_same_minute_but_before_the_promise_does_not_count():
    # Found in the demo: the wrong-code fax arrived at 15:00 and the correction was
    # requested at 15:00; the bad fax must not count as the corrected order.
    case = new_case()
    case.learn("pcp", "order_received", True, source="fax:1")
    c = promise(case, "pcp", "send a corrected order", fulfilled_by="order_received",
                due=T0 + timedelta(days=1))
    case.now = T0 + timedelta(days=2)
    assert reconcile(case) == [c]


def test_false_value_is_not_proof():
    case = new_case()
    c = promise(case, "supplier:a", "confirm delivery", fulfilled_by="delivery_confirmed",
                due=T0 + timedelta(days=1))
    case.learn("supplier:a", "delivery_confirmed", False, source="call:3")
    case.now = T0 + timedelta(days=2)
    assert reconcile(case) == [c]


def test_next_deadline_is_earliest_open_promise():
    case = new_case()
    assert next_deadline(case) is None
    promise(case, "pcp", "send order", fulfilled_by="order_received", due=T0 + timedelta(days=3))
    promise(case, "supplier:a", "confirm", fulfilled_by="delivery_confirmed", due=T0 + timedelta(days=1))
    assert next_deadline(case) == T0 + timedelta(days=1)


def test_promises_are_logged():
    case = new_case()
    promise(case, "pcp", "send order", fulfilled_by="order_received", due=T0 + timedelta(days=1))
    case.now = T0 + timedelta(days=2)
    reconcile(case)
    kinds = [e.kind for e in case.events if e.kind.startswith("promise")]
    assert kinds == ["promise", "promise_missed"]
