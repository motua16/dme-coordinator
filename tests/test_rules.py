from datetime import date, datetime

import pytest

from dme_coordinator.intake import eleanor_case
from dme_coordinator.models import WrittenOrder
from dme_coordinator.rules import (
    check_claim,
    claim_modifier,
    first_month_cost,
    supplier_verdict,
    validate_order,
)

T0 = datetime(2026, 12, 8, 21, 0)  # case opens; PCP visit was 3 days earlier (Dec 5)
S = "supplier:prairie-state-medical-supply"


@pytest.fixture
def case():
    c = eleanor_case(now=T0)
    c.now = datetime(2026, 12, 10, 11, 0)
    return c


def good_order(**changes) -> WrittenOrder:
    fields = dict(
        beneficiary_name="Eleanor Martinez", mbi=None, order_date=date(2026, 12, 9),
        item_description="Standard manual wheelchair", hcpcs="K0001", quantity=1,
        practitioner_name="Sarah Chen, MD", practitioner_npi="1234567893", signature="electronic",
    )
    fields.update(changes)
    return WrittenOrder(**fields)


def rules_hit(order, case):
    return sorted(p.rule for p in validate_order(order, case))


# --- R1: the standard written order -------------------------------------------------

def test_complete_order_passes(case):
    assert validate_order(good_order(), case) == []


def test_name_or_mbi_is_enough(case):
    assert rules_hit(good_order(beneficiary_name=None, mbi="1EG4-TE5-MK73"), case) == []
    assert rules_hit(good_order(beneficiary_name="Martinez, Eleanor"), case) == []


def test_wrong_or_missing_patient(case):
    assert rules_hit(good_order(beneficiary_name="Eleanor Ramirez"), case) == ["R1.1"]
    assert rules_hit(good_order(beneficiary_name=None), case) == ["R1.1"]
    assert rules_hit(good_order(mbi="9ZZ9-ZZ9-ZZ99"), case) == ["R1.1"]


def test_order_date_must_exist_and_fall_between_visit_and_today(case):
    assert rules_hit(good_order(order_date=None), case) == ["R1.2"]
    assert rules_hit(good_order(order_date=date(2026, 12, 11)), case) == ["R1.2"]  # future
    assert rules_hit(good_order(order_date=date(2026, 12, 1)), case) == ["R1.2"]  # before visit
    assert rules_hit(good_order(order_date=date(2026, 12, 5)), case) == []  # visit day


def test_item_must_be_a_standard_manual_wheelchair(case):
    assert rules_hit(good_order(hcpcs="K0003"), case) == ["R1.3"]
    assert rules_hit(good_order(hcpcs=None, item_description="Lightweight wheelchair"), case) == ["R1.3"]
    assert rules_hit(good_order(item_description="Transport chair"), case) == ["R1.3"]
    assert rules_hit(good_order(hcpcs=None, item_description=None), case) == ["R1.3"]
    # A general description is allowed by Medicare.
    assert rules_hit(good_order(hcpcs=None, item_description="Wheelchair"), case) == []


def test_quantity(case):
    assert rules_hit(good_order(quantity=2), case) == ["R1.4"]
    assert rules_hit(good_order(quantity=None), case) == []  # "if applicable"


def test_practitioner_name_or_npi(case):
    assert rules_hit(good_order(practitioner_name=None), case) == []
    assert rules_hit(good_order(practitioner_name="Dr. Sarah Chen", practitioner_npi=None), case) == []
    assert rules_hit(good_order(practitioner_name="Dr. Mark Chen"), case) == ["R1.5"]
    assert rules_hit(good_order(practitioner_name=None, practitioner_npi=None), case) == ["R1.5"]


def test_signature_required_and_not_stamped(case):
    assert rules_hit(good_order(signature="none"), case) == ["R1.6"]
    assert rules_hit(good_order(signature="stamped"), case) == ["R1.6"]


def test_several_problems_are_all_reported(case):
    bad = good_order(hcpcs="K0004", signature="none", order_date=None)
    assert rules_hit(bad, case) == ["R1.2", "R1.3", "R1.6"]


# --- Supplier qualification (R6 + operational rules) ---------------------------------

def answer(case, **answers):
    for k, v in answers.items():
        case.learn(S, k, v, source="call:1")


ALL_YES = dict(taking_new_medicare_patients=True, k0001_available=True,
               delivers_to_patient_zip=True, accepts_assignment=True)


def test_supplier_with_all_yes_is_qualified(case):
    answer(case, **ALL_YES)
    assert supplier_verdict(case, S) == ("qualified", [])


def test_no_assignment_disqualifies(case):
    answer(case, **{**ALL_YES, "accepts_assignment": False})
    verdict, reasons = supplier_verdict(case, S)
    assert verdict == "disqualified"
    assert reasons == ["accepts_assignment"]


def test_unanswered_question_means_unknown(case):
    answer(case, **{k: v for k, v in ALL_YES.items() if k != "k0001_available"})
    assert supplier_verdict(case, S) == ("unknown", ["k0001_available"])


def test_a_no_beats_an_unknown(case):
    answer(case, taking_new_medicare_patients=False)
    assert supplier_verdict(case, S)[0] == "disqualified"


# --- R3: claim modifier and claim check ---------------------------------------------

def test_kx_only_when_coverage_documented_and_home_assessed(case):
    assert claim_modifier(case, S) is None
    case.learn("pcp", "coverage_criteria_documented", True, source="call:2")
    assert claim_modifier(case, S) is None
    case.learn(S, "home_assessment_done", True, source="call:5")
    assert claim_modifier(case, S) == "KX"


def test_claim_must_match_order_and_carry_kx(case):
    case.learn("pcp", "coverage_criteria_documented", True, source="call:2")
    case.learn(S, "home_assessment_done", True, source="call:5")
    assert check_claim(case, S, good_order(), claim_hcpcs="K0001", modifier="KX") == []
    assert [p.rule for p in check_claim(case, S, good_order(), "K0002", "KX")] == ["R1.3"]
    assert [p.rule for p in check_claim(case, S, good_order(), "K0001", None)] == ["R3.4"]
    assert [p.rule for p in check_claim(case, S, good_order(signature="none"), "K0001", "KX")] == ["R1.6"]


def test_claim_blocked_when_kx_not_justified(case):
    problems = check_claim(case, S, good_order(), "K0001", "KX")
    assert [p.rule for p in problems] == ["R3.1"]


def test_ga_or_gz_on_a_covered_claim_is_blocked(case):
    # KX is justified, so a GA/GZ claim would wrongly tell Medicare it isn't covered (Eleanor could be billed in full)
    case.learn("pcp", "coverage_criteria_documented", True, source="call:2")
    case.learn(S, "home_assessment_done", True, source="call:5")
    for modifier in ("GA", "GZ", "GY"):
        assert [p.rule for p in check_claim(case, S, good_order(), "K0001", modifier)] == ["R3.2"]


def test_ga_or_gz_without_confirmed_coverage_is_escalated_not_billed(case):
    # escalate rather than bill GA/GZ when coverage isn't confirmed: a person decides
    assert [p.rule for p in check_claim(case, S, good_order(), "K0001", "GA")] == ["R3.2"]


# --- R6: what Eleanor pays ----------------------------------------------------------

def test_cost_with_deductible_already_met():
    assert first_month_cost(approved=100.0, deductible_remaining=0) == 20.0


def test_cost_with_full_deductible_remaining():
    assert first_month_cost(approved=100.0, deductible_remaining=283) == 100.0


def test_cost_with_partial_deductible():
    assert first_month_cost(approved=100.0, deductible_remaining=50) == 60.0  # 50 + 20% of 50
