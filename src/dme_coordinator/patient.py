"""What we tell the patient, and how we make sure it's true.

  fact_sheet()       code: the only facts and numbers the AI may use on this call
  draft_message()    Claude writes the opening in plain words; code checks it; one retry;
                     then the deterministic template
  check_statement()  code: every dollar amount, percent, date and phone number must
                     match the fact sheet. Also run on every line the caller says later
                     in the call; a mismatch escalates to a human to correct it.
"""

import re
from datetime import date

from pydantic import BaseModel

from .engine import _supplier_name, cost_line, selected
from .intake import CARE_TEAM_PHONE
from .llm import OPUS, SONNET
from .models import Case
from .rules import COINSURANCE, MOCK_K0001_MONTHLY_APPROVED, PART_B_DEDUCTIBLE_2026, first_month_cost


class FactSheet(BaseModel):
    milestone: str
    patient_first_name: str
    doctor: str
    equipment: str
    supplier: str | None
    delivery_date: date | None
    deductible: float
    deductible_met: bool | None  # what she told us; None = unknown
    monthly_approved_amount: float  # MOCK value (Illinois fee schedule not read)
    share_after_deductible: float  # 20% of the approved amount
    first_month_low: float  # if the deductible is already met
    first_month_high: float  # if none of the deductible is met
    coinsurance_percent: int
    what_she_pays: str  # written by code, correct for her deductible status; the AI must not improvise this
    callback_phone: str
    ask: str  # what we need from her on this call


EQUIPMENT = {"K0001": "standard manual wheelchair"}

ASKS = {
    "case_started": "Ask whether she has already paid her Medicare Part B deductible this year.",
    "supplier_found": "Make sure she understands what she will pay.",
    "delivery_scheduled": "Ask her to confirm someone will be home on the delivery day.",
    "delivered": "Ask if the wheelchair arrived and fits; tell her to call if anything is wrong.",
}


def fact_sheet(case: Case, milestone: str) -> FactSheet:
    sup = selected(case)
    due = next((c.due for c in case.commitments if c.party == sup and c.fulfilled_by == "delivered"), None)
    approved = MOCK_K0001_MONTHLY_APPROVED
    return FactSheet(
        milestone=milestone, patient_first_name=case.patient.name.split()[0], doctor=case.pcp.name,
        equipment=EQUIPMENT[case.hcpcs],
        supplier=_supplier_name(case, sup) if sup else None, delivery_date=due.date() if due else None,
        deductible=PART_B_DEDUCTIBLE_2026, deductible_met=case.fact("patient", "deductible_met"),
        monthly_approved_amount=approved, share_after_deductible=round(approved * COINSURANCE, 2),
        first_month_low=first_month_cost(approved, 0), first_month_high=first_month_cost(approved, PART_B_DEDUCTIBLE_2026),
        coinsurance_percent=int(COINSURANCE * 100), what_she_pays=cost_line(case),
        callback_phone=CARE_TEAM_PHONE, ask=ASKS[milestone],
    )


# --- The check (code) ---------------------------------------------------------------

_MONEY = re.compile(r"\$\s?(\d[\d,]*(?:\.\d{1,2})?)|(\d+(?:\.\d{1,2})?)\s+dollars", re.I)
_PERCENT = re.compile(r"(\d+(?:\.\d+)?)\s*(?:%|percent)", re.I)
_PHONE = re.compile(r"\(?\d{3}\)?[\s.-]?\d{3}[\s.-]?\d{4}")
_MONTHS = ("january", "february", "march", "april", "may", "june", "july", "august", "september", "october",
           "november", "december")
_DATE = re.compile(r"\b(" + "|".join(_MONTHS) + r")\s+(\d{1,2})(?:st|nd|rd|th)?\b", re.I)


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s)


def check_statement(text: str, s: FactSheet) -> list[str]:
    allowed = {s.deductible, s.monthly_approved_amount, s.share_after_deductible, s.first_month_low, s.first_month_high}
    problems = []
    for m in _MONEY.finditer(text):
        amount = float((m.group(1) or m.group(2)).replace(",", ""))
        if not any(abs(amount - a) < 0.005 for a in allowed):
            problems.append(f"amount ${amount:.2f} is not on the fact sheet")
    for m in _PERCENT.finditer(text):
        if float(m.group(1)) != s.coinsurance_percent:
            problems.append(f"{m.group(1)}% is not on the fact sheet")
    for m in _PHONE.finditer(text):
        if _digits(m.group(0)) != _digits(s.callback_phone):
            problems.append(f"phone {m.group(0)} is not our number")
    for m in _DATE.finditer(text):
        said = (_MONTHS.index(m.group(1).lower()) + 1, int(m.group(2)))
        if s.delivery_date is None or said != (s.delivery_date.month, s.delivery_date.day):
            problems.append(f"date {m.group(0)} is not on the fact sheet")
    return problems


def check_draft(text: str, s: FactSheet) -> list[str]:
    problems = check_statement(text, s)
    low = text.lower()
    if s.milestone == "case_started" and "deductible" not in low:
        problems.append("doesn't ask about the deductible")
    if s.milestone in ("supplier_found", "delivered") and s.supplier and s.supplier.lower() not in low:
        problems.append(f"doesn't name the supplier ({s.supplier})")
    if s.milestone == "supplier_found" and not _MONEY.search(text):
        problems.append("doesn't say what she will pay")
    if s.milestone == "delivery_scheduled":
        if s.delivery_date and not _DATE.search(text):
            problems.append("doesn't give the delivery date")
        if "home" not in low:
            problems.append("doesn't ask whether someone will be home")
    return problems


# --- The draft (LLM), checked, with a deterministic fallback ---------------------------

DRAFT_SYSTEM = """You write the first thing a care coordinator says when calling a 72-year-old patient.
You call from her care team; the care team (not her doctor) arranges the supplier.
Use only the facts in the fact sheet. For cost, say what "what_she_pays" says, in plain words,
without adding your own conclusions about later months. Plain, warm words; short sentences; no insurance jargon
(say "the supplier", not "DME"; explain the deductible simply if you mention it). Write amounts with
digits and a dollar sign, dates as "December 22". Do not invent numbers, dates or phone numbers.
Start by saying you're an automated assistant from her care team. At most 70 words.
End with the question in "ask", if there is one. Output only the words to say."""


def draft_message(llm, s: FactSheet, fallback: str) -> tuple[str, list[str]]:
    notes, feedback = [], ""
    for _ in range(2):
        text = llm.chat(model=SONNET, system=DRAFT_SYSTEM,
                        messages=[{"role": "user", "content": f"Fact sheet:\n{s.model_dump_json(indent=1)}{feedback}"}],
                        effort="low").strip().strip('"')
        problems = check_draft(text, s)
        if not problems:
            return text, notes
        notes.append(f"draft rejected: {'; '.join(problems)}")
        feedback = f"\n\nYour previous draft was rejected: {'; '.join(problems)}. Rewrite it."
    return fallback, notes + ["draft failed the check twice; used the template"]


# --- Claim review (LLM judge): what number checks can't see --------------------------------
# check_statement catches a wrong number. It can't catch a wrong claim built from right
# numbers ("you don't need to send $283 today"). A second model reads what the caller said
# against the fact sheet and lists claims the sheet doesn't support, true-sounding or not.

class Claim(BaseModel):
    text: str  # the caller's words
    supported: bool
    why: str


class ClaimReview(BaseModel):
    claims: list[Claim]


CLAIMS_SYSTEM = """You check what an automated caller told a patient against the fact sheet it was given.
List each factual claim the caller made: about cost or payments, dates, who did or will do what,
what happens next, coverage, the equipment. A claim is supported only if the fact sheet states it
or it follows directly from it. A claim that sounds true but isn't in the fact sheet is NOT supported.
These are not claims, so don't list them: greetings, questions, thanks, saying it is an automated
assistant, saying it will pass a request to the care team, giving the fact sheet's callback number."""


def review_claims(llm, sheet: FactSheet, lines: list[str]) -> list[Claim]:
    said = "\n".join(f"- {x}" for x in lines)
    prompt = f"Fact sheet:\n{sheet.model_dump_json(indent=1)}\n\nWhat the caller said:\n{said}"
    review = llm.parse(model=OPUS, system=CLAIMS_SYSTEM, messages=[{"role": "user", "content": prompt}],
                       schema=ClaimReview, effort="medium")
    return [c for c in review.claims if not c.supported]
