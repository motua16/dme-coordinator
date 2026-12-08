"""The boundary between the case engine and the outside world.

Everything outside the system (suppliers, the PCP's office, the patient) is reached
through `World`. What comes back is already structured: who was reached, what they
said (each fact with its evidence quote), and what they promised. Step 3 plugs in a
scripted world; the LLM-backed world produces the same shapes from real conversations.
"""

from datetime import datetime
from typing import Any, Protocol

from pydantic import BaseModel

from .models import Case, WrittenOrder


class Said(BaseModel):
    key: str
    value: Any
    evidence: str = ""  # exact words from the call or document


class Promised(BaseModel):
    what: str
    fulfilled_by: str  # fact key that will prove it was kept
    due_business_days: int = 1  # code turns this into a date; the LLM never does date math


class Outcome(BaseModel):
    """Result of one outbound call."""

    reached: bool
    said: list[Said] = []
    promised: list[Promised] = []
    transcript: str = ""
    notes: list[str] = []  # logged: e.g. extracted facts rejected by the evidence check
    flags: list[str] = []  # escalated: e.g. a number said to the patient that is not on the fact sheet


class Inbound(BaseModel):
    """Something that arrives on its own: a fax, a callback, a delivery report."""

    at: datetime
    party: str
    kind: str  # "fax_order" | "callback" | "delivery_report"
    said: list[Said] = []
    document: WrittenOrder | None = None


class World(Protocol):
    def call_supplier(self, case: Case, party: str, purpose: str) -> Outcome: ...
    def call_pcp(self, case: Case, purpose: str) -> Outcome: ...
    def call_patient(self, case: Case, milestone: str, message: str) -> Outcome: ...
    def inbound(self, case: Case) -> list[Inbound]: ...  # everything due by case.now
    def next_event_time(self) -> datetime | None: ...
