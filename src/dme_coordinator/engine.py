"""The case loop.

Each turn: take in what arrived (faxes, callbacks, delivery reports), settle promises,
ask the planner what to do, do it. When there is nothing to do, jump the clock to the
next moment something can change. The planner (`next_actions`) is a pure function of
case state, so every decision can be tested by building a state and asking it.
Escalation to a human is just another action, taken only on the rules listed below.
"""

from datetime import datetime, timedelta
from typing import NamedTuple

from .clock import add_business_days, is_business_hours, next_business_time
from .commitments import next_deadline, promise, reconcile
from .geo import rank_suppliers
from .models import Case
from .rules import (
    MOCK_K0001_MONTHLY_APPROVED,
    PART_B_DEDUCTIBLE_2026,
    SUPPLIER_QUESTIONS,
    check_claim,
    first_month_cost,
    supplier_verdict,
    validate_order,
)
from .world import Inbound, Outcome, World

# --- Policy knobs: operational choices, not Medicare rules -------------------------
CALL_MINUTES = 10
RETRY_AFTER = timedelta(hours=3)
MAX_NO_ANSWER = 3  # in a row, per party: drop a supplier, escalate the PCP office or a patient update
MAX_PCP_NUDGES = 2
MAX_ORDER_CORRECTIONS = 2
MAX_SUPPLIER_FOLLOW_UPS = 1  # a second missed promise after "yes" drops the supplier
DELIVERY_DAYS = 3  # deadline for a booked delivery when the supplier's own promise wasn't captured

MILESTONES = ("case_started", "supplier_found", "delivery_scheduled", "delivered")
BLOCKING_MILESTONES = {"delivery_scheduled"}  # the patient must confirm someone will be home

CALLS = {"request_order", "nudge_pcp", "request_correction", "call_supplier", "hand_off",
         "follow_up_supplier", "update_patient"}


class Action(NamedTuple):
    name: str
    target: str = ""
    reason: str = ""
    ref: int | None = None  # the missed commitment this action responds to
    rule: str = ""  # escalations cite the rule that requires a human
    source: str = ""  # tasks: the call that raised it, so a person can find the transcript

    @property
    def is_call(self) -> bool:
        return self.name in CALLS


# --- Reading case state --------------------------------------------------------------

def selected(case: Case) -> str | None:
    return case.fact("case", "selected_supplier")


def _open(case: Case, party: str) -> bool:
    return any(c.status == "open" and c.party == party for c in case.commitments)


def _ready(case: Case, key: str) -> bool:
    return case.now >= case.next_try.get(key, datetime.min)


def supplier_status(case: Case, party: str) -> str:
    if case.fact(party, "dropped"):
        return "dropped"
    verdict, _ = supplier_verdict(case, party)
    if verdict != "unknown":
        return verdict  # qualified | disqualified
    return "waiting" if _open(case, party) else "callable"


def _milestone_value(case: Case, m: str):
    """What 'told about m' should equal right now, or None if m hasn't happened.
    Keyed by supplier, so if the supplier changes the patient is told again."""
    sup = selected(case)
    if m == "case_started":
        return True
    if sup is None:
        return None
    if m == "supplier_found" or case.fact(sup, m):  # delivery_scheduled / delivered
        return sup
    return None


def _due_milestone(case: Case) -> str | None:
    for m in MILESTONES:
        value = _milestone_value(case, m)
        if value is not None and case.fact("patient", f"told_{m}") != value:
            return m
    return None


QUEUED = {"OPS.patient_requested_human", "OPS.patient_confused_about_cost", "OPS.unverified_statement"}


# --- The planner ---------------------------------------------------------------------

def next_actions(case: Case) -> list[Action]:
    if case.status != "open":
        return []
    acts: list[Action] = []
    open_now = is_business_hours(case.now)

    # Medical necessity is the doctor's call (R2). The system never decides it.
    if case.fact("pcp", "coverage_criteria_documented") is False:
        return [Action("escalate", "pcp", "PCP office says the chart does not document the coverage criteria",
                       rule="R2")]
    if case.fact("patient", "received_equipment") is False:
        return [Action("escalate", "patient", "supplier reports delivery, but the patient says it hasn't arrived",
                       rule="OPS.delivery_disputed")]
    # Patient-side needs queue a task for a person; coordination keeps going (a business decision).
    # One task per call she asked on: a question on a later call must not fold into an earlier task.
    asked = next((f for f in reversed(case.facts) if f.subject == "patient" and f.key == "wants_human"), None)
    if asked and asked.value and not any(e.context.get("source") == asked.source for e in case.open_tasks):
        acts.append(Action("escalate", "patient", "patient asked for a person, or has a question for the care team",
                           rule="OPS.patient_requested_human", source=asked.source))
    if case.fact("patient", "understands_cost") is False and not case.has_task("OPS.patient_confused_about_cost"):
        acts.append(Action("escalate", "patient", "patient still confused about what she owes after an explanation",
                           rule="OPS.patient_confused_about_cost"))

    # 1. Promises that were just missed.
    for c in case.commitments:
        if c.status != "missed" or c.handled:
            continue
        if c.party == "pcp":
            if case.attempts.get("nudge:pcp", 0) >= MAX_PCP_NUDGES:
                return [Action("escalate", "pcp", f"PCP office missed {MAX_PCP_NUDGES + 1} deadlines for the "
                               "written order", ref=c.id, rule="OPS.pcp_unresponsive")]
            if open_now and _ready(case, "pcp"):
                acts.append(Action("nudge_pcp", "pcp", f"missed: {c.what}", ref=c.id))
        elif c.party.startswith("supplier:"):
            if c.fulfilled_by in SUPPLIER_QUESTIONS or case.fact(c.party, "dropped"):
                acts.append(Action("acknowledge_miss", c.party, f"missed: {c.what}; back in the call queue", ref=c.id))
            elif case.attempts.get(f"follow_up:{c.party}", 0) >= MAX_SUPPLIER_FOLLOW_UPS:
                acts.append(Action("drop_supplier", c.party, f"said yes, then missed: {c.what}", ref=c.id))
            elif open_now and _ready(case, c.party):
                acts.append(Action("follow_up_supplier", c.party, f"missed: {c.what}", ref=c.id))
        else:
            return [Action("escalate", c.party, f"missed: {c.what}", ref=c.id, rule="OPS.missed_promise")]

    # 2. The written order: request it, then get it corrected until it passes R1.
    order_valid = case.fact("pcp", "order_valid")
    if order_valid is not True and not _open(case, "pcp") and not any(a.target == "pcp" for a in acts):
        if not case.fact("pcp", "order_requested"):
            if open_now and _ready(case, "pcp"):
                acts.append(Action("request_order", "pcp", "no written order yet; a verbal order can't be billed (R1.7)"))
        elif order_valid is False:
            if case.attempts.get("correction:pcp", 0) >= MAX_ORDER_CORRECTIONS:
                return [Action("escalate", "pcp", "order still invalid after corrections",
                               rule="OPS.order_uncorrectable")]
            if open_now and _ready(case, "pcp"):
                acts.append(Action("request_correction", "pcp", "; ".join(case.fact("pcp", "order_problems"))))

    # 3. Find a supplier: nearest first, skipping anyone ruled out or being waited on.
    current = selected(case)
    if current is None:
        ranked = [f"supplier:{s.id}" for s, _ in rank_suppliers(case.patient.address, case.suppliers)]
        status = {p: supplier_status(case, p) for p in ranked}
        qualified = [p for p in ranked if status[p] == "qualified"]
        if qualified:
            acts.append(Action("select_supplier", qualified[0], "nearest supplier with all four answers yes"))
        elif not any(status[p] in ("callable", "waiting") for p in ranked):
            return [Action("escalate", "case", "every supplier in the directory is disqualified, unreachable "
                           "or dropped", rule="OPS.suppliers_exhausted")]
        else:
            ready = [p for p in ranked if status[p] == "callable" and _ready(case, p)]
            if ready and open_now:
                acts.append(Action("call_supplier", ready[0], "nearest supplier not yet ruled out"))

    # 4. Hand-off: a valid order and a qualified supplier.
    elif order_valid is True and not case.fact(current, "order_sent") and open_now and _ready(case, current):
        acts.append(Action("hand_off", current, "valid order + qualified supplier: send order, schedule delivery"))

    # 5. Keep the patient in the loop.
    m = _due_milestone(case)
    if m and open_now and _ready(case, "patient"):
        acts.append(Action("update_patient", "patient", m))

    # 6. Done.
    if (current and case.fact(current, "delivered") and case.fact("case", "claim_ok")
            and case.fact("patient", "told_delivered") == current):
        tasks = [a for a in acts if a.name == "escalate"]  # queued this step; must not be dropped
        if case.open_tasks or tasks:  # the case isn't done until a person has handled every queued task
            return tasks + [Action("escalate", "case", "delivered, claim checked, patient informed; waiting for a "
                                   f"person to close {len(case.open_tasks) + len(tasks)} queued task(s)",
                                   rule="OPS.human_tasks_open")]
        acts.append(Action("close_case", "case", "delivered, claim matches the order, patient informed"))
    return acts


# --- Carrying out actions --------------------------------------------------------------

def _due(now: datetime, business_days: int) -> datetime:
    return add_business_days(now, business_days).replace(hour=17, minute=0, second=0, microsecond=0)


def _source(case: Case, kind: str) -> str:
    case.attempts["ids"] = case.attempts.get("ids", 0) + 1
    return f"{kind}:{case.attempts['ids']}"


def _apply(case: Case, party: str, out: Outcome | Inbound, src: str) -> None:
    for s in out.said:
        case.learn(party, s.key, s.value, source=src, evidence=s.evidence)
    for p in getattr(out, "promised", []):
        promise(case, party, p.what, p.fulfilled_by, _due(case.now, p.due_business_days), source=src)


def _drop(case: Case, party: str, reason: str, why: str) -> None:
    case.learn(party, "dropped", reason, source="system", evidence=why)
    if selected(case) == party:
        case.learn("case", "selected_supplier", None, source="system", evidence=f"{party} dropped: {reason}")


def _no_answer(case: Case, key: str) -> int:
    n = case.attempts[f"no_answer:{key}"] = case.attempts.get(f"no_answer:{key}", 0) + 1
    case.next_try[key] = next_business_time(case.now + RETRY_AFTER)
    return n


def _call(case: Case, party: str, purpose: str, out: Outcome) -> str:
    src = _source(case, "call")
    case.log("call", f"{'reached' if out.reached else 'no answer'}: {party} ({purpose})",
             party=party, purpose=purpose, reached=out.reached, source=src, transcript=out.transcript)
    for note in out.notes:
        case.log("rejected", note, party=party, source=src)
    for flag in out.flags:
        case.escalate(f"unverified statement to {party}: {flag}", "OPS.unverified_statement",
                      blocking=False, source=src)
    if out.reached:
        case.attempts.pop(f"no_answer:{party}", None)
        _apply(case, party, out, src)
    return src


def _mark_handled(case: Case, ref: int | None) -> None:
    if ref is not None:
        case.commitments[ref - 1].handled = True


def execute(case: Case, world: World, a: Action) -> None:
    case.log("action", f"{a.name} {a.target}: {a.reason}", name=a.name, target=a.target)
    if a.name == "escalate":
        _mark_handled(case, a.ref)
        extra = {"source": a.source} if a.source else {}
        case.escalate(a.reason, a.rule, blocking=a.rule not in QUEUED, party=a.target, **extra)
    elif a.name == "acknowledge_miss":
        _mark_handled(case, a.ref)
    elif a.name == "drop_supplier":
        _mark_handled(case, a.ref)
        _drop(case, a.target, "ghosted", a.reason)
    elif a.name == "select_supplier":
        case.learn("case", "selected_supplier", a.target, source="system", evidence=a.reason)
    elif a.name == "close_case":
        case.status = "done"
    elif a.name in ("request_order", "nudge_pcp", "request_correction"):
        _pcp_call(case, world, a)
    elif a.name in ("call_supplier", "hand_off", "follow_up_supplier"):
        _supplier_call(case, world, a)
    elif a.name == "update_patient":
        _patient_call(case, world, a.reason)
    if a.is_call:
        case.now += timedelta(minutes=CALL_MINUTES)


def _pcp_call(case: Case, world: World, a: Action) -> None:
    out = world.call_pcp(case, a.name)
    _call(case, "pcp", a.name, out)
    if not out.reached:
        if _no_answer(case, "pcp") >= MAX_NO_ANSWER:  # without this, a silent office is called forever
            case.escalate(f"PCP office did not answer {MAX_NO_ANSWER} calls in a row", "OPS.pcp_unreachable",
                          attempts=MAX_NO_ANSWER)
        return
    _mark_handled(case, a.ref)
    if a.name == "request_order":
        case.learn("pcp", "order_requested", True, source="system")
    elif a.name == "nudge_pcp":
        case.attempts["nudge:pcp"] = case.attempts.get("nudge:pcp", 0) + 1
    else:
        case.attempts["correction:pcp"] = case.attempts.get("correction:pcp", 0) + 1
    if not out.promised:  # every request gets a deadline, even if they didn't give one
        promise(case, "pcp", "send the signed written order", "order_received", _due(case.now, 2), source="policy")


def _supplier_call(case: Case, world: World, a: Action) -> None:
    party = a.target
    purpose = {"call_supplier": "screen", "hand_off": "hand_off", "follow_up_supplier": "follow_up"}[a.name]
    out = world.call_supplier(case, party, purpose)
    _call(case, party, purpose, out)
    if not out.reached:
        if _no_answer(case, party) >= MAX_NO_ANSWER:
            _drop(case, party, "unreachable", f"no answer {MAX_NO_ANSWER} times")
        return
    _mark_handled(case, a.ref)
    if purpose == "screen":
        verdict, missing = supplier_verdict(case, party)
        if verdict == "unknown" and not out.promised:
            promise(case, party, f"call back about {missing[0]}", missing[0], _due(case.now, 1), source="policy")
        return
    if purpose == "hand_off":
        case.learn(party, "order_sent", True, source="system", evidence="faxed the signed written order")
    else:
        case.attempts[f"follow_up:{party}"] = case.attempts.get(f"follow_up:{party}", 0) + 1
    open_keys = {c.fulfilled_by for c in case.commitments if c.party == party and c.status == "open"}
    if case.fact(party, "delivery_scheduled"):
        if "delivered" not in open_keys:  # a booked delivery is always watched
            promise(case, party, "deliver the wheelchair", "delivered", _due(case.now, DELIVERY_DAYS), source="policy")
    elif not open_keys:
        promise(case, party, "confirm a delivery date", "delivery_scheduled", _due(case.now, 1), source="policy")


def _patient_call(case: Case, world: World, milestone: str) -> None:
    out = world.call_patient(case, milestone, patient_message(case, milestone))
    _call(case, "patient", milestone, out)
    if out.reached:
        case.learn("patient", f"told_{milestone}", _milestone_value(case, milestone), source="call")
        return
    tries = _no_answer(case, f"patient:{milestone}")
    case.next_try["patient"] = case.next_try.pop(f"patient:{milestone}")
    if tries < MAX_NO_ANSWER:
        return
    if milestone in BLOCKING_MILESTONES:
        case.escalate(f"patient unreachable to confirm {milestone}", "OPS.patient_unreachable",
                      attempts=MAX_NO_ANSWER)
    else:  # not blocking: leave a voicemail and move on
        case.learn("patient", f"told_{milestone}", _milestone_value(case, milestone), source="voicemail")


# --- Things that arrive on their own --------------------------------------------------

def apply_inbound(case: Case, ev: Inbound) -> None:
    src = _source(case, ev.kind)
    case.log("inbound", f"{ev.kind} from {ev.party}", party=ev.party, inbound_kind=ev.kind, source=src)
    _apply(case, ev.party, ev, src)
    if ev.document is not None:
        case.orders.append(ev.document)
        case.learn("pcp", "order_received", True, source=src)
        problems = validate_order(ev.document, case)
        case.learn("pcp", "order_valid", not problems, source="rules")
        if problems:
            case.learn("pcp", "order_problems", [f"{p.rule}: {p.message}" for p in problems], source="rules")
            case.log("order_invalid", "; ".join(p.message for p in problems), rules=[p.rule for p in problems])
        else:
            case.log("order_valid", "written order passes R1.1-R1.6")
    if ev.kind == "delivery_report" and ev.party == selected(case) and case.fact(ev.party, "delivered"):
        problems = check_claim(case, ev.party, case.orders[-1], case.fact(ev.party, "claim_hcpcs") or "",
                               case.fact(ev.party, "claim_modifier"))
        case.learn("case", "claim_ok", not problems, source="rules",
                   evidence="; ".join(f"{p.rule}: {p.message}" for p in problems))
        if problems:
            case.escalate("claim check failed: " + "; ".join(p.message for p in problems), "OPS.claim_check",
                          rules=[p.rule for p in problems])


# --- Patient messages (templates; with --llm, drafted by Claude from the fact sheet) --

def _supplier_name(case: Case, party: str | None) -> str:
    return next((s.name for s in case.suppliers if f"supplier:{s.id}" == party), "the supplier")


def cost_line(case: Case) -> str:
    approved = MOCK_K0001_MONTHLY_APPROVED
    low, high = first_month_cost(approved, 0), first_month_cost(approved, PART_B_DEDUCTIBLE_2026)
    met = case.fact("patient", "deductible_met")
    if met is True:
        return f"Your share should be about ${low:.2f} a month (20% of Medicare's approved amount)."
    if met is False:
        return (f"Until your ${PART_B_DEDUCTIBLE_2026:.0f} Part B deductible is met you pay Medicare's approved "
                f"amount, about ${high:.2f} a month; after that about ${low:.2f} a month.")
    return (f"Until your ${PART_B_DEDUCTIBLE_2026:.0f} Part B deductible is met, you pay Medicare's approved amount, "
            f"about ${high:.2f} a month; once it's met, about ${low:.2f} a month. If you've already met it this year, "
            f"it's about ${low:.2f} a month from the start.")


def patient_message(case: Case, milestone: str) -> str:
    first = case.patient.name.split()[0]
    sup = selected(case)
    name = _supplier_name(case, sup)
    due = next((c.due for c in case.commitments if c.party == sup and c.fulfilled_by == "delivered"), None)
    return {
        "case_started": f"Hi {first}, we're arranging your standard manual wheelchair. We're getting the signed "
                        f"order from {case.pcp.name} and finding a Medicare supplier near you. Have you paid your "
                        f"${PART_B_DEDUCTIBLE_2026:.0f} Medicare Part B deductible this year?",
        "supplier_found": f"Good news: {name} can supply your wheelchair and accepts Medicare assignment. "
                          f"{cost_line(case)}",
        "delivery_scheduled": f"{name} will deliver your wheelchair by {due:%A %B %d}. "
                              f"Can you confirm someone will be home?" if due else
                              f"{name} is scheduling your delivery. Can you confirm someone will be home?",
        "delivered": f"Your wheelchair from {name} has been delivered. Call us if anything doesn't fit right.",
    }[milestone]


# --- The loop ---------------------------------------------------------------------------

def _next_wake(case: Case, world: World) -> datetime | None:
    times = [t for t in case.next_try.values() if t > case.now]
    if (d := next_deadline(case)) is not None:
        times.append(d + timedelta(minutes=1))
    if (e := world.next_event_time()) is not None:
        times.append(e)
    if not is_business_hours(case.now):
        times.append(next_business_time(case.now))
    return min(times) if times else None


def run(case: Case, world: World, until: datetime, max_steps: int = 5000) -> Case:
    for _ in range(max_steps):
        if case.status != "open" or case.now > until:
            return case
        for ev in world.inbound(case):
            apply_inbound(case, ev)
        reconcile(case)
        acts = next_actions(case)
        for a in acts:
            if case.status == "open":
                execute(case, world, a)
        if acts:
            continue
        wake = _next_wake(case, world)
        if wake is None:
            case.escalate("nothing left to do and nothing to wait for", "OPS.stuck")
            return case
        case.now = max(wake, case.now + timedelta(minutes=1))
    case.escalate("step limit reached", "OPS.loop_guard")
    return case
