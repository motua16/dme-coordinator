from datetime import datetime, timedelta

from dme_coordinator.intake import eleanor_case, load_suppliers

T0 = datetime(2026, 12, 8, 21, 0)


def test_eleanor_case_matches_intake():
    case = eleanor_case(now=T0)
    assert case.patient.name == "Eleanor Martinez"
    assert case.patient.zip == "60625"
    assert case.patient.supplemental is None
    assert case.pcp.phone == "(312) 555-0198"
    assert case.hcpcs == "K0001"
    assert len(case.suppliers) == 12
    # Intake status is recorded as facts, with intake as the source.
    assert case.fact("pcp", "verbal_order_in_chart") is True
    assert case.fact("pcp", "order_received") is None


def test_supplier_directory_has_only_name_phone_address():
    suppliers = load_suppliers()
    first = suppliers[0]
    assert first.name == "Lakeshore Home Medical Equipment"
    assert first.phone == "(312) 555-0142"
    assert first.zip == "60614"
    assert first.id == "lakeshore-home-medical-equipment"
    assert len({s.id for s in suppliers}) == 12


def test_latest_fact_wins_and_history_is_kept():
    case = eleanor_case(now=T0)
    case.learn("supplier:x", "in_stock", True, source="call:1", evidence="Yes, we have it.")
    case.now += timedelta(days=1)
    case.learn("supplier:x", "in_stock", False, source="call:2", evidence="We just ran out.")
    assert case.fact("supplier:x", "in_stock") is False
    assert len([f for f in case.facts if f.subject == "supplier:x"]) == 2


def test_log_and_escalate_stamp_simulated_time():
    case = eleanor_case(now=T0)
    case.log("note", "case opened")
    case.escalate("supplier list exhausted", rule="OPS.suppliers_exhausted", tried=12)
    assert case.events[-1].at == T0
    assert case.escalations[0].rule == "OPS.suppliers_exhausted"
    assert case.escalations[0].context == {"tried": 12}
    assert case.status == "needs_human"
