"""Case state: everything the system knows about one patient's case.

Plain data, no LLM and no I/O. The simulated clock lives on the case (`case.now`),
so every fact, promise and event is stamped with simulated time.
"""

from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel


class Patient(BaseModel):
    name: str
    age: int
    dob: date  # MOCK: not in intake; PCP offices verify identity with it
    address: str
    zip: str
    phone: str  # MOCK: not in intake
    mbi: str  # MOCK: Medicare Beneficiary Identifier, not in intake
    plan: str
    supplemental: str | None = None


class PCP(BaseModel):
    name: str
    practice: str
    phone: str
    npi: str  # MOCK: not in intake


class Supplier(BaseModel):
    """Exactly what the directory gives us: name, phone, address. Nothing else."""

    id: str
    name: str
    phone: str
    address: str
    zip: str


class WrittenOrder(BaseModel):
    """The PCP's standard written order (SWO), as structured fields.

    In the running system an LLM extracts this from the faxed or portal document;
    `rules.validate_order` then checks it. The LLM never decides validity.
    """

    beneficiary_name: str | None = None
    mbi: str | None = None
    order_date: date | None = None
    item_description: str | None = None
    hcpcs: str | None = None
    quantity: int | None = None
    practitioner_name: str | None = None
    practitioner_npi: str | None = None
    signature: Literal["handwritten", "electronic", "stamped", "none"] = "none"


class Fact(BaseModel):
    """Something we learned, and where we learned it. Facts are append-only."""

    subject: str  # "pcp", "patient", "supplier:<id>"
    key: str  # "order_received", "taking_new_patients", ...
    value: Any
    source: str  # "intake", "call:3", "fax:1"
    evidence: str = ""  # exact quote from the transcript or document
    at: datetime


class Commitment(BaseModel):
    """A promise someone made, with a deadline.

    Kept when a truthy fact `fulfilled_by` about `party` is learned after the
    promise (by position in the fact log, since times can tie) and by the deadline. Missed when the deadline passes without one.
    """

    id: int
    party: str
    what: str
    fulfilled_by: str
    due: datetime
    created_at: datetime
    after_fact: int = 0  # proof must be a fact learned after this many facts (not just at a later time)
    source: str = ""
    status: Literal["open", "kept", "missed"] = "open"
    handled: bool = False  # set once the policy has acted on a miss


class Escalation(BaseModel):
    at: datetime
    reason: str
    rule: str  # the rule or policy that required a human
    blocking: bool = True  # False: a task queued for a person while the case keeps going
    context: dict[str, Any] = {}


class Event(BaseModel):
    at: datetime
    kind: str
    msg: str
    data: dict[str, Any] = {}


class Case(BaseModel):
    id: str
    now: datetime  # the simulated clock
    patient: Patient
    pcp: PCP
    hcpcs: str = "K0001"
    suppliers: list[Supplier] = []
    facts: list[Fact] = []
    commitments: list[Commitment] = []
    escalations: list[Escalation] = []
    events: list[Event] = []
    orders: list[WrittenOrder] = []  # every order document received, latest last
    attempts: dict[str, int] = {}  # bookkeeping: "call:<party>", "nudge:pcp", ...
    next_try: dict[str, datetime] = {}  # bookkeeping: don't retry <key> before this time
    status: Literal["open", "done", "needs_human"] = "open"

    def log(self, kind: str, msg: str, **data: Any) -> None:
        self.events.append(Event(at=self.now, kind=kind, msg=msg, data=data))

    def learn(self, subject: str, key: str, value: Any, source: str, evidence: str = "") -> Fact:
        fact = Fact(subject=subject, key=key, value=value, source=source, evidence=evidence, at=self.now)
        self.facts.append(fact)
        return fact

    def fact(self, subject: str, key: str, default: Any = None) -> Any:
        """Latest value learned for (subject, key)."""
        for f in reversed(self.facts):
            if f.subject == subject and f.key == key:
                return f.value
        return default

    def escalate(self, reason: str, rule: str, blocking: bool = True, **context: Any) -> None:
        """Blocking: stop the case for a person. Non-blocking: queue a task for a person; keep going."""
        self.escalations.append(Escalation(at=self.now, reason=reason, rule=rule, blocking=blocking, context=context))
        if blocking:
            self.status = "needs_human"
        self.log("escalation" if blocking else "human_task", reason, rule=rule, **context)

    @property
    def open_tasks(self) -> list[Escalation]:
        return [e for e in self.escalations if not e.blocking]  # a person closes these outside the system

    def has_task(self, rule: str) -> bool:
        return any(e.rule == rule for e in self.open_tasks)
