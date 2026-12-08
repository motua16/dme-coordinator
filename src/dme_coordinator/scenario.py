"""Scripted world: deterministic stand-ins for the suppliers, the PCP's office and the patient.

Used by the tests, and to run the whole case loop with no LLM at all. Each party has
a script: the n-th call to that party gets the n-th response, and once the script runs
out nobody answers. A response can schedule things that arrive later on their own
(a fax, a delivery report).

`eleanor_world()` is the demo story. It hits every failure mode in the brief.
"""

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from .clock import add_business_days
from .models import Case, WrittenOrder
from .world import Inbound, Outcome, Promised, Said


@dataclass
class Later:
    kind: str
    delay: timedelta | None = None
    business_days: int | None = None  # alternatively: n business days later at `hour`
    hour: int = 14
    said: list[Said] = field(default_factory=list)
    document: WrittenOrder | None = None

    def when(self, now: datetime) -> datetime:
        if self.business_days is not None:
            return add_business_days(now, self.business_days).replace(hour=self.hour, minute=0)
        return now + (self.delay or timedelta())


@dataclass
class Scripted:
    outcome: Outcome
    later: list[Later] = field(default_factory=list)


def _said(said: dict[str, Any] | None) -> list[Said]:
    """{"key": value} or {"key": (value, "exact quote")}."""
    out = []
    for k, v in (said or {}).items():
        value, evidence = v if isinstance(v, tuple) else (v, "")
        out.append(Said(key=k, value=value, evidence=evidence))
    return out


def answer(said: dict[str, Any] | None = None, promised=(), later=(), transcript: str = "") -> Scripted:
    return Scripted(Outcome(reached=True, said=_said(said), promised=list(promised), transcript=transcript),
                    list(later))


def no_answer() -> Scripted:
    return Scripted(Outcome(reached=False))


def fax(delay: timedelta, order: WrittenOrder) -> Later:
    return Later(kind="fax_order", delay=delay, document=order)


def yes_to_all() -> dict[str, Any]:
    return {
        "taking_new_medicare_patients": (True, "Yes, we're taking new Medicare patients."),
        "k0001_available": (True, "We have standard wheelchairs in stock."),
        "delivers_to_patient_zip": (True, "60625, sure, we deliver there."),
        "accepts_assignment": (True, "We accept assignment, every rental month."),
    }


class ScriptedWorld:
    def __init__(self, suppliers: dict[str, list[Scripted]] | None = None,
                 pcp: list[Scripted] | None = None, patient: list[Scripted] | None = None):
        self.suppliers = suppliers or {}
        self.pcp = pcp or []
        self.patient = patient or []
        self._calls: dict[str, int] = defaultdict(int)
        self._pending: list[Inbound] = []

    def _next(self, case: Case, party: str, script: list[Scripted]) -> Outcome:
        i = self._calls[party]
        self._calls[party] += 1
        if i >= len(script):
            return Outcome(reached=False)
        for later in script[i].later:
            self._pending.append(Inbound(at=later.when(case.now), party=party, kind=later.kind,
                                         said=later.said, document=later.document))
        return script[i].outcome

    def call_supplier(self, case: Case, party: str, purpose: str) -> Outcome:
        return self._next(case, party, self.suppliers.get(party, []))

    def call_pcp(self, case: Case, purpose: str) -> Outcome:
        return self._next(case, "pcp", self.pcp)

    def call_patient(self, case: Case, milestone: str, message: str) -> Outcome:
        return self._next(case, "patient", self.patient)

    def inbound(self, case: Case) -> list[Inbound]:
        due = sorted((e for e in self._pending if e.at <= case.now), key=lambda e: e.at)
        self._pending = [e for e in self._pending if e.at > case.now]
        return due

    def next_event_time(self) -> datetime | None:
        return min((e.at for e in self._pending), default=None)


# --- The demo story ------------------------------------------------------------------

VALID_ORDER = WrittenOrder(
    beneficiary_name="Eleanor Martinez", order_date=date(2026, 12, 5),
    item_description="Standard manual wheelchair", hcpcs="K0001", quantity=1,
    practitioner_name="Sarah Chen, MD", practitioner_npi="1234567893", signature="electronic",
)
WRONG_CODE_ORDER = VALID_ORDER.model_copy(update={"hcpcs": "K0003", "item_description": "Lightweight wheelchair"})


def eleanor_world() -> ScriptedWorld:
    return ScriptedWorld(
        pcp=[
            # Wed: request taken... and it falls in a hole (no fax ever comes).
            answer(said={"coverage_criteria_documented": (True, "Dr. Chen's note says she can't get to the "
                                                                "bathroom safely with her walker."),
                         "order_request_received": (True, "Got it, I'll put it in Dr. Chen's queue.")},
                   promised=[Promised(what="send the signed written order", fulfilled_by="order_received",
                                      due_business_days=2)]),
            # Mon nudge: "we never got it". The fax that follows has the wrong code.
            answer(said={"order_request_received": (False, "I'm not seeing any wheelchair request in our system.")},
                   promised=[Promised(what="send the signed written order today", fulfilled_by="order_received",
                                      due_business_days=0)],
                   later=[fax(timedelta(hours=6), WRONG_CODE_ORDER)]),
            # Correction request: the corrected order arrives the next morning.
            answer(promised=[Promised(what="send a corrected order", fulfilled_by="order_received",
                                      due_business_days=1)],
                   later=[fax(timedelta(hours=20), VALID_ORDER)]),
        ],
        suppliers={
            "supplier:northside-careplus-equipment": [
                answer(said={"taking_new_medicare_patients": (False, "We're not accepting new Medicare "
                                                                     "patients right now.")}),
            ],
            "supplier:prairie-state-medical-supply": [
                answer(said=yes_to_all()),
                # Says yes at hand-off... then goes silent, twice.
                answer(said={"delivery_scheduled": (False, "I don't have a delivery date yet.")},
                       promised=[Promised(what="call back with a delivery date", fulfilled_by="delivery_scheduled",
                                          due_business_days=1)]),
                answer(said={"delivery_scheduled": (False, "I still don't have the date.")},
                       promised=[Promised(what="call back this afternoon with a delivery date",
                                          fulfilled_by="delivery_scheduled", due_business_days=0)]),
            ],
            "supplier:belmont-medical-equipment": [no_answer()],
            "supplier:halsted-home-health-supply": [
                answer(said={"taking_new_medicare_patients": (True, "Sure, we take Medicare."),
                             "delivers_to_patient_zip": (False, "We only deliver in 60657 and 60614.")}),
            ],
            "supplier:lincoln-park-dme-services": [
                answer(said=yes_to_all()),
                answer(said={"delivery_scheduled": (True, "We can bring it Tuesday and do the home check then.")},
                       promised=[Promised(what="deliver the wheelchair and do the home assessment",
                                          fulfilled_by="delivered", due_business_days=2)],
                       later=[Later(kind="delivery_report", business_days=2, hour=14, said=_said({
                           "delivered": (True, "Delivered, signed for by Eleanor Martinez."),
                           "home_assessment_done": (True, "Doorways and bathroom access are fine for the chair."),
                           "claim_hcpcs": ("K0001", "Billing K0001 with KX."),
                           "claim_modifier": ("KX", "Billing K0001 with KX."),
                       }))]),
            ],
        },
        patient=[
            no_answer(),  # goes quiet at first
            answer(said={"deductible_met": (False, "I haven't been to the doctor much this year.")}),
            answer(said={"understands_cost": (True, "Oh, okay, so it's not all at once. I understand.")}),
            no_answer(), no_answer(),  # quiet again
            answer(said={"understands_cost": (True, "Okay, that makes sense.")}),  # told about Lincoln Park
            answer(said={"delivery_window_confirmed": (True, "Yes, my daughter will be here Tuesday.")}),
            answer(said={"received_equipment": (True, "Yes, it came this afternoon.")}),
        ],
    )
