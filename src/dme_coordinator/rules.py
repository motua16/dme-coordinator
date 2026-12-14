"""Deterministic Medicare and business rules. Every check cites an ID from RULES.md.

No LLM in this module, on purpose: whether an order is valid, whether a supplier
qualifies, which modifier goes on the claim, and what the patient owes are
decisions, and decisions live in code you can test and audit.
"""

import re

from pydantic import BaseModel

from .models import Case, WrittenOrder

# R2/R1.3: words that mean a different wheelchair base than K0001 (standard manual).
OTHER_BASE_WORDS = ("hemi", "lightweight", "light weight", "heavy duty", "heavy-duty", "ultra",
                    "transport", "power", "motorized", "electric", "tilt", "custom", "scooter")

# R6 + operational rules: every answer must be yes for a supplier to qualify.
SUPPLIER_QUESTIONS = ("taking_new_medicare_patients", "k0001_available",
                      "delivers_to_patient_zip", "accepts_assignment")

PART_B_DEDUCTIBLE_2026 = 283.00  # R6.1, verified [S6]
COINSURANCE = 0.20  # R6.2
MOCK_K0001_MONTHLY_APPROVED = 30.00  # MOCK: Illinois fee schedule not read (R6)


class Problem(BaseModel):
    rule: str
    message: str


# --- R1: the standard written order -------------------------------------------------

_TITLES = {"dr", "md", "do", "np", "pa", "mr", "mrs", "ms"}


def _name_tokens(name: str) -> list[str]:
    if "," in name:  # "Martinez, Eleanor" -> "Eleanor Martinez"; "Sarah Chen, MD" stays
        last, rest = name.split(",", 1)
        if rest.strip().lower().strip(".") not in _TITLES:
            name = f"{rest} {last}"
    words = re.findall(r"[a-z]+", name.lower())
    return [w for w in words if w not in _TITLES]


def same_person(a: str, b: str) -> bool:
    """Same last name and same first initial: tolerant of titles and "Last, First"."""
    ta, tb = _name_tokens(a), _name_tokens(b)
    return bool(ta and tb) and ta[-1] == tb[-1] and ta[0][0] == tb[0][0]


def _describes_k0001(order: WrittenOrder) -> bool:
    desc = (order.item_description or "").lower()
    if any(w in desc for w in OTHER_BASE_WORDS):
        return False
    if order.hcpcs:
        return order.hcpcs.strip().upper() == "K0001"
    return "wheelchair" in desc  # a general description is allowed (R1.3)


def validate_order(order: WrittenOrder, case: Case) -> list[Problem]:
    p: list[Problem] = []
    pt, pcp = case.patient, case.pcp

    # R1.1 name or MBI; anything present must match this patient.
    if not (order.beneficiary_name or order.mbi):
        p.append(Problem(rule="R1.1", message="No beneficiary name or MBI"))
    elif (order.beneficiary_name and not same_person(order.beneficiary_name, pt.name)) or \
            (order.mbi and order.mbi.replace("-", "") != pt.mbi.replace("-", "")):
        p.append(Problem(rule="R1.1", message=f"Order is for a different patient: {order.beneficiary_name or order.mbi}"))

    # R1.2 order date: present, not in the future, not before the visit.
    visit = case.fact("pcp", "visit_date")
    if order.order_date is None:
        p.append(Problem(rule="R1.2", message="No order date"))
    elif order.order_date > case.now.date():
        p.append(Problem(rule="R1.2", message=f"Order date {order.order_date} is in the future"))
    elif visit and order.order_date < visit:
        p.append(Problem(rule="R1.2", message=f"Order date {order.order_date} is before the visit on {visit}"))

    # R1.3 the item must be a standard manual wheelchair.
    if not _describes_k0001(order):
        p.append(Problem(rule="R1.3", message=f"Item is not a standard manual wheelchair (K0001): "
                                              f"{order.hcpcs or ''} {order.item_description or ''}".strip()))

    # R1.4 quantity, if given, is one.
    if order.quantity is not None and order.quantity != 1:
        p.append(Problem(rule="R1.4", message=f"Quantity {order.quantity}, expected 1"))

    # R1.5 practitioner name or NPI; anything present must match the PCP.
    if not (order.practitioner_name or order.practitioner_npi):
        p.append(Problem(rule="R1.5", message="No treating practitioner name or NPI"))
    elif (order.practitioner_name and not same_person(order.practitioner_name, pcp.name)) or \
            (order.practitioner_npi and order.practitioner_npi != pcp.npi):
        p.append(Problem(rule="R1.5", message=f"Practitioner does not match {pcp.name}"))

    # R1.6 signed, and not with a stamp.
    if order.signature in ("none", "stamped"):
        p.append(Problem(rule="R1.6", message=f"Signature is {order.signature}"))

    return p


# --- Supplier qualification ----------------------------------------------------------

def supplier_verdict(case: Case, supplier: str) -> tuple[str, list[str]]:
    """'disqualified' if any answer is no, 'unknown' if any is missing, else 'qualified'.

    Returns the verdict and the questions behind it (the no's, or the unanswered ones).
    """
    answers = {q: case.fact(supplier, q) for q in SUPPLIER_QUESTIONS}
    noes = [q for q, a in answers.items() if a is False]
    if noes:
        return "disqualified", noes
    missing = [q for q, a in answers.items() if a is None]
    if missing:
        return "unknown", missing
    return "qualified", []


# --- R3: claim modifier and claim check ----------------------------------------------

def claim_modifier(case: Case, supplier: str) -> str | None:
    """KX only when the coverage criteria are documented (R2, confirmed by the PCP's office)
    and the supplier has done the home assessment (R5.1 = criterion C). Otherwise None:
    the system blocks and escalates rather than billing GA/GZ: that's a person's call."""
    if case.fact("pcp", "coverage_criteria_documented") and case.fact(supplier, "home_assessment_done"):
        return "KX"
    return None


def check_claim(case: Case, supplier: str, order: WrittenOrder, claim_hcpcs: str,
                modifier: str | None) -> list[Problem]:
    """Last gate before the supplier bills: the claim must match a valid order."""
    problems = validate_order(order, case)
    if claim_hcpcs.strip().upper() != "K0001":
        problems.append(Problem(rule="R1.3", message=f"Claim bills {claim_hcpcs}, order is for K0001"))
    if modifier is None:
        problems.append(Problem(rule="R3.4", message="Claim line has no KX/GA/GY/GZ modifier"))
    elif modifier == "KX" and claim_modifier(case, supplier) != "KX":
        problems.append(Problem(rule="R3.1", message="KX not justified: coverage or home assessment not confirmed"))
    elif modifier != "KX":  # GA/GZ/GY say "not covered": the patient could be billed in full, so a person decides
        problems.append(Problem(rule="R3.2", message=f"Claim billed {modifier}, not KX: a person must review"))
    return problems


# --- R6: what the patient pays -------------------------------------------------------

def first_month_cost(approved: float, deductible_remaining: float) -> float:
    """Deductible first, then 20% of the rest. Assumes the supplier accepts assignment."""
    from_deductible = min(approved, deductible_remaining)
    return round(from_deductible + COINSURANCE * (approved - from_deductible), 2)
