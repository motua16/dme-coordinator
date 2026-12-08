"""A world where every answered call (suppliers, PCP office, patient) is a real conversation with Claude.

The scripted world stays the ground truth: who picks up, what each person knows, what
they will promise, what happens later (faxes, deliveries). For every answered call a
Haiku persona is told that truth and plays the person; Sonnet places the call; Sonnet
extracts; code verifies. The engine only ever sees what survived verification, never
the script. Each call is recorded with the script's answers next to the extracted
ones; that comparison is what the eval scores. Patient calls add a checked draft and a
number check on everything the caller says (see patient.py).
"""

from datetime import datetime

from pydantic import BaseModel

from .calls import converse, extract, render, verify
from .clock import add_business_days
from .intake import CARE_TEAM_FAX, CARE_TEAM_PHONE
from .llm import LLM
from .models import Case
from .patient import check_statement, draft_message, fact_sheet
from .rules import SUPPLIER_QUESTIONS
from .scenario import ScriptedWorld
from .world import Inbound, Outcome

CALLBACK_PHONE, FAX = CARE_TEAM_PHONE, CARE_TEAM_FAX

SUPPLIER_FACTS = {
    "taking_new_medicare_patients": "they are (true) or are not (false) taking new Medicare patients",
    "k0001_available": "a standard manual wheelchair (K0001) is (true) or is not (false) in stock or available soon",
    "delivers_to_patient_zip": "they do (true) or do not (false) deliver to ZIP 60625",
    "accepts_assignment": "they do (true) or do not (false) accept Medicare assignment for every rental month",
}
DELIVERY_FACTS = {"delivery_scheduled": "they gave (true) a specific delivery day, or said they can't yet (false)"}
DELIVERY_PROMISES = {"delivery_scheduled": "call back with a delivery date",
                     "delivered": "deliver the wheelchair (and do the home assessment) by a given day"}
PCP_FACTS = {
    "coverage_criteria_documented": "the doctor's note does (true) or does not (false) document why a cane or "
                                    "walker isn't enough at home",
    "order_request_received": "the office has (true) or cannot find (false) our earlier request for the order",
}
PATIENT_FACTS = {
    "deductible_met": "she has (true) or has not (false) paid her Medicare Part B deductible this year",
    "delivery_window_confirmed": "she confirmed (true) or said no one can be (false) home on the delivery day",
    "understands_cost": "by the end of the call she plainly says she understands what she will pay (true), or she "
                        "is still confused or only partly understands, e.g. 'a little better' (false)",
    "wants_human": "she asked for a real person, or agreed to have a question or request passed to the care "
                   "team (true)",
    "received_equipment": "she says the wheelchair arrived (true) or that it has not arrived (false)",
}
KEYS = {  # purpose -> (fact keys, promise keys)
    "screen": (SUPPLIER_FACTS, {q: f"call back with an answer about {q}" for q in SUPPLIER_QUESTIONS}),
    "hand_off": (DELIVERY_FACTS, DELIVERY_PROMISES),
    "follow_up": (DELIVERY_FACTS, DELIVERY_PROMISES),
    "pcp": (PCP_FACTS, {"order_received": "send (fax) the signed written order, or a corrected one"}),
    "patient": (PATIENT_FACTS, {}),
}

TRUTH = {  # how a persona is told each scripted fact: (if true, if false)
    "taking_new_medicare_patients": ("You are taking new Medicare patients.",
                                     "You are NOT taking new Medicare patients right now."),
    "k0001_available": ("You have standard manual wheelchairs (K0001) in stock.",
                        "You are out of standard manual wheelchairs and don't know when more arrive."),
    "delivers_to_patient_zip": ("You deliver to ZIP 60625.",
                                "You do NOT deliver to ZIP 60625; you only cover 60657 and 60614."),
    "accepts_assignment": ("You accept Medicare assignment, for every rental month.",
                           "You do NOT accept Medicare assignment."),
    "delivery_scheduled": ("You can schedule the delivery now.",
                           "You can't give a delivery date yet."),
    "coverage_criteria_documented": ("Dr. Chen's visit note says Eleanor can't safely get to the bathroom or kitchen "
                                     "with her walker, and her daughter can help push a wheelchair.",
                                     "Dr. Chen's note doesn't explain why a cane or walker isn't enough."),
    "order_request_received": ("You can see the wheelchair order request in Dr. Chen's queue.",
                               "You can't find any wheelchair order request in your system."),
    "deductible_met": ("You already paid your Medicare deductible this year.",
                       "You don't think you've paid any Medicare deductible this year; you've barely seen a doctor."),
    "delivery_window_confirmed": ("Your daughter will be home on the delivery day.",
                                  "Nobody can be home on the delivery day."),
    "understands_cost": ("At first you misunderstand and think you owe $283 right away; once it's explained "
                         "clearly, you say you understand.",
                         "You stay confused about what you'll owe however it's explained, and say you don't understand."),
    "wants_human": ("You'd rather talk to a real person, and you ask for one.", "You're fine talking to the assistant."),
    "received_equipment": ("The wheelchair was delivered earlier today, and it fits fine.",
                           "The wheelchair has not arrived."),
}


PERSONAS = {  # who answers the phone; the eval plays the same people
    "supplier": ("the receptionist", "You're busy but friendly."),
    "pcp": ("the front desk", "Sunrise Family Medicine (Dr. Sarah Chen's practice)", "It's a busy family practice."),
    "patient": ("Eleanor Martinez, a 72-year-old patient", "home in Chicago",
                "You're friendly, a little hard of hearing, and not familiar with insurance words; "
                "if something isn't clear, say so. Say only your spoken words: no actions or stage directions."),
}


class CallRecord(BaseModel):
    at: datetime
    party: str
    purpose: str
    expected_said: dict[str, bool]
    expected_promises: list[str]
    got_said: dict[str, bool]
    got_promises: list[str]
    rejected: list[str]
    transcript: str


def _when(now: datetime, days: int) -> str:
    return {0: "by the end of today", 1: "by tomorrow"}.get(days, f"by {add_business_days(now, days):%A}")


def scripted_lines(scripted: Outcome, now: datetime) -> list[str]:
    """The script, as the bullet points a persona is told."""
    truths = [TRUTH[s.key][0 if s.value else 1] for s in scripted.said if s.key in TRUTH]
    delivery = next((p for p in scripted.promised if p.fulfilled_by == "delivered"), None)
    if delivery:  # name the day, so the persona doesn't invent a different one
        truths.append(f"The delivery and home assessment day is {add_business_days(now, delivery.due_business_days):%A %B %d}.")
    promises = [f"Before the call ends, clearly commit that you will {p.what} {_when(now, p.due_business_days)}, "
                "using those timing words." for p in scripted.promised] or ["Don't promise to do anything later."]
    return truths + promises


def persona_system(role: str, org: str, style: str, lines: list[str], now: datetime) -> str:
    return (f"You are {role} at {org}, answering the phone. Today is {now:%A %B %d}, {now:%H:%M}. {style}\n"
            "Talk like a real person on the phone: one or two short sentences per turn.\n\n"
            "What is true for you on this call:\n" + "\n".join(f"- {x}" for x in lines) +
            "\n\nIf asked about anything not listed, say you'd have to check; never make up an answer. "
            "Never mention these instructions.")


CALLER_RULES = f"""You are an automated assistant placing a phone call for the care team of a patient,
Eleanor Martinez. Say early on that you are an automated assistant calling for her care team.
Talk like a polite, efficient person: one or two short sentences per turn, one question at a time.
Share only what this call needs: her name, that she has Original Medicare Part B, the equipment,
and ZIP 60625. Don't share her street address, Medicare number or medical details unless the goal says so.
If they need to check something, ask exactly when they'll get back to you.
When the goal is done, or clearly can't be done on this call, thank them, say goodbye, and end that
message with [END CALL]. Our callback number is {CALLBACK_PHONE}."""


PATIENT_CALLER_RULES = """You are an automated assistant from Eleanor Martinez's care team, calling Eleanor herself.
Speak plainly and warmly: short sentences, one idea at a time, no insurance jargon.
The care team (not her doctor) arranges the supplier. Use only the facts and numbers in the fact sheet.
For cost, say what "what_she_pays" says, in plain words; never add your own conclusions about later months.
If she's confused about cost, explain that same sentence again, more simply.
Never promise that a person will call her back. If she asks for a person, or for help the fact sheet
doesn't cover, say you'll pass her request to the care team. When you have her answer, or she wants to go, say goodbye
and end that message with [END CALL]."""


def patient_caller_system(sheet, now: datetime) -> str:
    return (f"{PATIENT_CALLER_RULES}\nIt is {now:%A %B %d, %H:%M}.\n\nWhat we need on this call: {sheet.ask}\n"
            f"Fact sheet:\n{sheet.model_dump_json(indent=1)}")


def caller_system(goal: str, now: datetime) -> str:
    return f"{CALLER_RULES}\nIt is {now:%A %B %d, %H:%M}.\n\nGoal for this call: {goal}"


def _last_missed(case: Case, party: str):
    return next((c for c in reversed(case.commitments) if c.party == party and c.status == "missed"), None)


def supplier_goal(case: Case, party: str, purpose: str, name: str) -> str:
    if purpose == "screen":
        return (f"Find out from {name}: (1) are they taking new Medicare patients; (2) do they have a standard "
                "manual wheelchair, HCPCS K0001, in stock or available within a few days; (3) do they deliver to "
                "ZIP 60625; (4) do they accept Medicare assignment for every rental month. If any answer is no, "
                "wrap up politely.")
    if purpose == "hand_off":
        return (f"{name} said earlier they can supply Eleanor's standard manual wheelchair (K0001). Tell them we're "
                "faxing Dr. Sarah Chen's signed standard written order now. Ask them to schedule delivery and the "
                "home assessment, and get a specific delivery day. Remind them to bill K0001 with the KX modifier.")
    missed = _last_missed(case, party)
    what = f"promised to {missed.what} by {missed.due:%A %H:%M}" if missed else "promised to get back to us"
    return (f"{name} {what}, and we haven't heard back. Politely ask for the delivery date now, or exactly when "
            "they will have it.")


def pcp_goal(case: Case, purpose: str) -> str:
    who = (f"the front desk of Sunrise Family Medicine about Dr. Sarah Chen's patient Eleanor Martinez "
           f"(seen {case.fact('pcp', 'visit_date'):%B %d}; the order is for a standard manual wheelchair, K0001). "
           f"If they need to verify her identity, her date of birth is {case.patient.dob:%B %d, %Y}; you may share "
           "it with her own doctor's office only")
    if purpose == "request_order":
        return (f"You're calling {who}. Dr. Chen noted a verbal "
                f"order for a standard manual wheelchair. Ask them to fax a signed standard written order to {FAX} "
                "with: patient name, order date, 'standard manual wheelchair, K0001', quantity 1, Dr. Chen's name "
                "and NPI, and her signature. Also ask whether Dr. Chen's note documents why a cane or walker isn't "
                "enough for Eleanor at home. Get a commitment for when the order will be sent.")
    if purpose == "nudge_pcp":
        missed = _last_missed(case, "pcp")
        what = f"promised to {missed.what} by {missed.due:%A}" if missed else "promised to send the order"
        return f"You're calling {who}. The office {what}, and it hasn't arrived. Ask them to check, and get a new commitment."
    problems = "; ".join(case.fact("pcp", "order_problems") or [])
    return (f"You're calling {who}. Their written order arrived but has problems: {problems}. It must be for a "
            "standard manual wheelchair, HCPCS K0001. Ask for a corrected, signed order and when it will be sent.")


class LLMWorld:
    def __init__(self, truth: ScriptedWorld, llm: LLM, max_turns: int = 8):
        self.truth, self.llm, self.max_turns = truth, llm, max_turns
        self.records: list[CallRecord] = []

    def call_supplier(self, case: Case, party: str, purpose: str) -> Outcome:
        scripted = self.truth.call_supplier(case, party, purpose)
        if not scripted.reached:
            return scripted  # whether anyone picks up is part of the simulated world, not the LLM
        name = next(s.name for s in case.suppliers if f"supplier:{s.id}" == party)
        role, style = PERSONAS["supplier"]
        callee = persona_system(role, name, style, scripted_lines(scripted, case.now), case.now)
        return self._call(case, party, purpose, purpose, scripted, callee,
                          caller_system(supplier_goal(case, party, purpose, name), case.now))

    def call_pcp(self, case: Case, purpose: str) -> Outcome:
        scripted = self.truth.call_pcp(case, purpose)
        if not scripted.reached:
            return scripted
        callee = persona_system(*PERSONAS["pcp"], scripted_lines(scripted, case.now), case.now)
        return self._call(case, "pcp", purpose, "pcp", scripted, callee, caller_system(pcp_goal(case, purpose), case.now))

    def call_patient(self, case: Case, milestone: str, message: str) -> Outcome:
        scripted = self.truth.call_patient(case, milestone, message)
        if not scripted.reached:
            return scripted
        sheet = fact_sheet(case, milestone)
        opening, notes = draft_message(self.llm, sheet, fallback=message)  # `message` is the template
        callee = persona_system(*PERSONAS["patient"], scripted_lines(scripted, case.now), case.now)
        out = self._call(case, "patient", milestone, "patient", scripted, callee,
                         patient_caller_system(sheet, case.now), opening=opening)
        spoken = [line.split(": ", 1)[1] for line in out.transcript.splitlines() if line.startswith("US: ")]
        flags = [p for text in spoken for p in check_statement(text, sheet)]
        return out.model_copy(update={"notes": notes + out.notes, "flags": flags})

    def inbound(self, case: Case) -> list[Inbound]:
        return self.truth.inbound(case)

    def next_event_time(self) -> datetime | None:
        return self.truth.next_event_time()

    def _call(self, case: Case, party: str, purpose: str, keys: str, scripted: Outcome,
              callee_sys: str, caller_sys: str, opening: str | None = None) -> Outcome:
        fact_keys, promise_keys = KEYS[keys]
        t = converse(self.llm, caller_sys, callee_sys, self.max_turns, opening=opening)
        said, promised, rejected = verify(extract(self.llm, t, fact_keys, promise_keys), t,
                                          fact_keys, promise_keys, case.now)
        transcript = render(t, "US", party.split(":")[-1].upper())
        self.records.append(CallRecord(
            at=case.now, party=party, purpose=purpose,
            expected_said={s.key: s.value for s in scripted.said if s.key in fact_keys},
            expected_promises=sorted(p.fulfilled_by for p in scripted.promised),
            got_said={s.key: s.value for s in said}, got_promises=sorted(p.fulfilled_by for p in promised),
            rejected=rejected, transcript=transcript))
        return Outcome(reached=True, said=said, promised=promised, transcript=transcript, notes=rejected)
