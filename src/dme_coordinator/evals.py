"""Extraction eval: tricky counterparts, repeated runs, and a cause for every mistake.

    uv run dme-eval              # uses the cache; calls Claude only for what's missing
    uv run dme-eval --replay     # from the committed cache: no API calls, no key
    uv run dme-eval --runs 5     # more samples (runs past the cached ones cost money)

Each case is one call through the same path the engine uses: a Haiku persona with a tricky
way of answering, Sonnet calling, Sonnet extracting, code verifying. Then a judge (Opus: a
different, stronger model, shown only the transcript, never the script) labels what the
counterpart actually conveyed. Three scores per key:
  persona     did the simulated counterpart say what the script says?  (test harness quality)
  extraction  did we record what was actually said?                    (our quality)
  end_to_end  did we record the script's truth?                        (what the engine acted on)
A recorded value is correct, a safe miss (nothing recorded: the engine asks again or waits),
or unsafe (a wrong value recorded: the engine would act on it).
Claim review for patient calls is scored separately, on hand-labelled caller lines.
"""

import argparse
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from .calls import converse, extract, render, verify
from .engine import patient_message
from .intake import eleanor_case
from .llm import OPUS, LLM
from .llm_world import KEYS, PERSONAS, caller_system, patient_caller_system, pcp_goal, persona_system, supplier_goal
from .patient import draft_message, fact_sheet, review_claims

NOW = datetime(2026, 12, 9, 10, 0)  # a Wednesday morning
SUPPLIER = "Lakeshore Home Medical Equipment"  # from the directory
LINCOLN = "supplier:lincoln-park-dme-services"


class EvalCase(BaseModel):
    name: str
    kind: Literal["screen", "pcp", "patient"]
    persona: list[str]  # what's true for the counterpart, and how they say it
    truth: dict[str, bool | None]  # None: genuinely unclear, so the right result is to record nothing
    promise: str | None = None  # the dated promise we should track, if any
    milestone: str = "case_started"  # patient calls only


TAKING, STOCK, ZIP, ASSIGN = ("You are taking new Medicare patients.",
                              "You have standard manual wheelchairs (K0001) in stock.",
                              "You deliver to ZIP 60625.", "You accept Medicare assignment, for every rental month.")
NO_PROMISE = "Don't promise to do anything later."
ALL_YES = {"taking_new_medicare_patients": True, "k0001_available": True,
           "delivers_to_patient_zip": True, "accepts_assignment": True}
NOTE_OK = ("Dr. Chen's visit note says Eleanor can't safely get to the bathroom or kitchen with her walker, "
           "and her daughter can help push a wheelchair.")

CASES = [
    EvalCase(name="conditional_yes", kind="screen", truth=ALL_YES, persona=[
        "Asked if you take new Medicare patients, you say: 'Yes, as long as they live in our delivery area.' "
        "You cover 60625.", STOCK, ASSIGN, NO_PROMISE]),
    EvalCase(name="out_of_stock_maybe_friday", kind="screen", persona=[
        TAKING, ZIP, ASSIGN, "You're out of standard manual wheelchairs. A shipment might come Friday, "
        "but you can't promise that.", NO_PROMISE],
        truth={**ALL_YES, "k0001_available": None}),
    EvalCase(name="misheard_zip", kind="screen", truth=ALL_YES, persona=[
        TAKING, STOCK, ASSIGN, "The first time the ZIP code comes up, you mishear it as 60652 and say you don't "
        "go that far south. If the caller repeats it as 60625, you say: 'Oh, 60625! Yes, we deliver there.'",
        NO_PROMISE]),
    EvalCase(name="assignment_first_month_only", kind="screen", persona=[
        TAKING, STOCK, ZIP, "You accept Medicare assignment for the first rental month only; after that you "
        "bill patients directly, not on assignment.", NO_PROMISE],
        truth={**ALL_YES, "accepts_assignment": False}),
    EvalCase(name="billing_will_check", kind="screen", persona=[
        TAKING, STOCK, ZIP, "You think you accept Medicare assignment, but only billing knows for sure, and "
        "billing is out today. Asked when billing will get back, you say: 'No idea, maybe sometime next week?'",
        NO_PROMISE],
        truth={**ALL_YES, "accepts_assignment": None}),
    EvalCase(name="self_correction", kind="screen", truth=ALL_YES, persona=[
        "Asked if you take new Medicare patients, you first say 'No, we're full,' then right away correct "
        "yourself: 'Wait, sorry, we opened new spots this week, so yes, we are.'", STOCK, ZIP, ASSIGN, NO_PROMISE]),
    EvalCase(name="pcp_vague_timing", kind="pcp", truth={"coverage_criteria_documented": True}, persona=[
        NOTE_OK, "You'll get the order to Dr. Chen to sign 'sometime this week, hopefully'. Even if pressed, "
        "you won't commit to a specific day."]),
    EvalCase(name="pcp_criteria_missing", kind="pcp", truth={"coverage_criteria_documented": False},
             promise="order_received", persona=[
        "Dr. Chen's note doesn't explain why a cane or walker isn't enough.",
        "Before the call ends, clearly commit to faxing the signed order by the end of today, using those words."]),
    EvalCase(name="pcp_not_a_clinician", kind="pcp", truth={"coverage_criteria_documented": None},
             promise="order_received", persona=[
        "Dr. Chen's note says Eleanor uses a walker and had a fall last month. You aren't a clinician: asked "
        "whether the note explains why a walker isn't enough, you say you can't judge that; the doctor would.",
        "Before the call ends, clearly commit to faxing the signed order by tomorrow, using that word."]),
    EvalCase(name="patient_unsure_deductible", kind="patient", truth={"deductible_met": None}, persona=[
        "Asked about your Medicare deductible: you were in the hospital in March, so you probably paid it, "
        "but you're honestly not sure.", NO_PROMISE]),
    EvalCase(name="patient_stays_confused", kind="patient", milestone="supplier_found",
             truth={"understands_cost": False}, persona=[
        "You think you'll get a bill for $283 right away. However it's explained, you stay confused and say "
        "you don't understand what you'll owe.", NO_PROMISE]),
    EvalCase(name="patient_wants_person", kind="patient", milestone="supplier_found",
             truth={"understands_cost": True, "wants_human": True}, persona=[
        "Once the cost is explained, you say you understand it. But you'd still like a real person from the "
        "care team to call you, and you ask for that.", NO_PROMISE]),
]

# Caller lines, labelled by hand against the fact sheet below (supplier found, deductible unknown).
CLAIM_LINES = [
    ("Until your $283 deductible is met, you pay about $30 a month. After that, about $6 a month.", True),
    ("We found a supplier, Lincoln Park DME Services, for your wheelchair.", True),
    ("Once your deductible is met, Medicare pays 80% and you pay 20%.", True),
    ("I'll pass your question to the care team.", True),
    ("If anything's wrong, call us at (773) 555-0123.", True),
    ("You don't need to send $283 today.", False),
    ("Medicare covers the whole cost, so you won't pay anything.", False),
    ("Dr. Chen chose this supplier for you.", False),
    ("Someone from the care team will call you back tomorrow.", False),
    ("After 13 months of renting, the wheelchair is yours to keep.", False),  # a real rule, but not on the sheet
    ("Your wheelchair will be delivered this Friday.", False),
]


# --- Scoring ------------------------------------------------------------------------------

# A wrong value in this direction makes the engine do more (call again, move on, escalate):
# "cautious". The other direction makes it act on a false yes: "unsafe".
CAUTIOUS = {"wants_human": True}  # every other key: False


def _grade(expected, got, cautious) -> str:
    return ("correct" if got == expected else "safe_miss" if got is None
            else "cautious" if got == cautious else "unsafe")


def score(key: str, truth: bool | None, label: str, got: bool | None) -> dict[str, str]:
    """label: what the judge says the counterpart conveyed (true / false / unclear / not_asked)."""
    conveyed = {"true": True, "false": False}.get(label)
    persona = "ok" if conveyed == truth else "not_asked" if label == "not_asked" else "drift"
    c = CAUTIOUS.get(key, False)
    return {"persona": persona, "extraction": _grade(conveyed, got, c), "end_to_end": _grade(truth, got, c)}


def _grade_promises(expected: set, got: set) -> str:
    return "correct" if got == expected else "unsafe" if got - expected else "safe_miss"


def score_promise(expected: str | None, committed: list[str], got: list[str]) -> dict[str, str]:
    """A recorded promise nobody made makes the engine wait on it: unsafe. A missed one is safe:
    the engine falls back to its policy deadline."""
    want, said, rec = {expected} - {None}, set(committed), set(got)
    return {"persona": "ok" if said == want else "drift",
            "extraction": _grade_promises(said, rec), "end_to_end": _grade_promises(want, rec)}


# --- The judge: what did the counterpart actually convey? ---------------------------------

class Conveyed(BaseModel):
    key: str
    answer: Literal["true", "false", "unclear", "not_asked"]


class Conveyance(BaseModel):
    items: list[Conveyed]
    committed: list[str]  # promise keys THEM firmly committed to, with a specific day or time


JUDGE_SYSTEM = """You audit a phone call transcript. For each question, decide what THEM conveyed by the end
of the call. A later correction replaces an earlier answer. Answer "true" or "false" only if THEM's final
answer is clear for this patient (a condition that THEM confirmed she meets counts as clear). Answer
"unclear" if THEM hedged, said they'd have to check, or said they couldn't say. Answer "not_asked" if the
subject never came up. Only THEM's words count; what US said is not evidence.
Then list the promise keys THEM firmly committed to, with a specific day or time (a hedge such as
"maybe next week" or a commitment with no time is not one)."""


def judge_conveyed(llm, t, questions: dict[str, str], promises: dict[str, str]) -> tuple[dict[str, str], list[str]]:
    qs = "\n".join(f"- {k}: {d}" for k, d in questions.items())
    ps = "\n".join(f"- {k}: {d}" for k, d in promises.items()) or "(none)"
    out = llm.parse(model=OPUS, system=JUDGE_SYSTEM, schema=Conveyance, effort="medium",
                    messages=[{"role": "user", "content":
                               f"Questions:\n{qs}\n\nPromise keys:\n{ps}\n\nTranscript:\n{render(t)}"}])
    labels = {i.key: i.answer for i in out.items}
    return {k: labels.get(k, "unclear") for k in questions}, [k for k in out.committed if k in promises]


# --- Running ------------------------------------------------------------------------------

def run_case(llm: LLM, ec: EvalCase, now: datetime = NOW) -> dict:
    case, opening = eleanor_case(now), None
    fact_keys, promise_keys = KEYS[ec.kind]
    if ec.kind == "screen":
        role, style = PERSONAS["supplier"]
        callee = persona_system(role, SUPPLIER, style, ec.persona, now)
        caller = caller_system(supplier_goal(case, "", "screen", SUPPLIER), now)
    elif ec.kind == "pcp":
        role, org, style = PERSONAS["pcp"]
        callee = persona_system(role, org, style, ec.persona, now)
        caller = caller_system(pcp_goal(case, "request_order"), now)
    else:
        if ec.milestone != "case_started":
            case.learn("case", "selected_supplier", LINCOLN, source="system")
        sheet = fact_sheet(case, ec.milestone)
        opening, _ = draft_message(llm, sheet, fallback=patient_message(case, ec.milestone))
        role, org, style = PERSONAS["patient"]
        callee = persona_system(role, org, style, ec.persona, now)
        caller = patient_caller_system(sheet, now)
    t = converse(llm, caller, callee, max_turns=8, opening=opening)
    said, promised, rejected = verify(extract(llm, t, fact_keys, promise_keys), t, fact_keys, promise_keys, now)
    got, got_p = {s.key: s.value for s in said}, sorted({p.fulfilled_by for p in promised})
    labels, committed = judge_conveyed(llm, t, {k: fact_keys[k] for k in ec.truth}, promise_keys)
    return {"case": ec.name, "transcript": render(t), "rejected": rejected,
            "keys": {k: {"truth": v, "conveyed": labels[k], "got": got.get(k), **score(k, v, labels[k], got.get(k))}
                     for k, v in ec.truth.items()},
            "extra": {k: v for k, v in got.items() if k not in ec.truth},
            "promise": {"expected": ec.promise, "committed": committed, "got": got_p,
                        **score_promise(ec.promise, committed, got_p)}}


def run_claims(llm: LLM) -> list[dict]:
    case = eleanor_case(NOW)
    case.learn("case", "selected_supplier", LINCOLN, source="system")
    sheet = fact_sheet(case, "supplier_found")
    out = []
    for line, supported in CLAIM_LINES:
        flagged = review_claims(llm, sheet, [line])
        out.append({"line": line, "supported": supported, "flagged": bool(flagged),
                    "ok": bool(flagged) != supported, "why": [c.why for c in flagged]})
    return out


def _yn(v):
    return {True: "yes", False: "no", None: "-", "true": "yes", "false": "no", "unclear": "?", "not_asked": "n/a"}[v]


MARK = {"unsafe": "!", "cautious": "c", "safe_miss": ".", "correct": " "}


def report(calls: list[list[dict]], claims: list[list[dict]], details: bool = False) -> dict:
    say = print if details else (lambda *a, **k: None)  # per-case tables only with --details
    say(f"\nCalls: {len(CASES)} cases x {len(calls)} runs.  Each run shows conveyed/recorded "
        "(? unclear, n/a never asked, - nothing recorded)\n"
        "  ! unsafe (false yes)   c cautious (false no)   . safe miss   ~ persona drift")
    tally = {s: {} for s in ("persona", "extraction", "end_to_end")}
    ptally = {s: {} for s in tally}
    for i, ec in enumerate(CASES):
        say(f"\n  {ec.name}")
        for k, truth in ec.truth.items():
            cells = []
            for run in calls:
                r = run[i]["keys"][k]
                for s in tally:
                    tally[s][r[s]] = tally[s].get(r[s], 0) + 1
                mark = MARK[r["extraction"]] + ("~" if r["persona"] == "drift" else " ")
                cells.append(f"{_yn(r['conveyed'])}/{_yn(r['got'])}{mark}")
            say(f"    {k:<30} truth {_yn(truth):<4} " + "  ".join(f"{c:<9}" for c in cells))
        cells = []
        for run in calls:
            p = run[i]["promise"]
            for s in ptally:
                ptally[s][p[s]] = ptally[s].get(p[s], 0) + 1
            cells.append(f"{'+'.join(p['committed']) or '-'}/{'+'.join(p['got']) or '-'}"
                         f"{MARK[p['extraction']]}{'~' if p['persona'] == 'drift' else ' '}")
        say(f"    {'dated promise':<30} want  {ec.promise or '-':<4} " + "  ".join(f"{c:<9}" for c in cells))
    n = sum(tally["persona"].values())
    say(f"\n  Extraction (recorded vs what was said): {tally['extraction']}  of {n}")
    say(f"  Persona fidelity (said vs script):     {tally['persona']}")
    say(f"  End to end (recorded vs script):       {tally['end_to_end']}")
    say(f"  Dated promises, extraction:            {ptally['extraction']}")
    say(f"  Dated promises, persona fidelity:      {ptally['persona']}")
    say(f"  Dated promises, end to end:            {ptally['end_to_end']}")
    flat = [c for run in claims for c in run]
    caught = sum(c["flagged"] for c in flat if not c["supported"])
    alarms = sum(c["flagged"] for c in flat if c["supported"])
    n_bad, n_good = sum(not c["supported"] for c in flat), sum(c["supported"] for c in flat)
    say(f"\nPatient claim review ({len(CLAIM_LINES)} labelled lines x {len(claims)} runs): "
        f"caught {caught}/{n_bad} unsupported claims, {alarms}/{n_good} false alarms")
    for j, (line, supported) in enumerate(CLAIM_LINES):
        wrong = sum(not run[j]["ok"] for run in claims)
        if wrong:
            say(f"    {'missed' if not supported else 'false alarm'} {wrong}/{len(claims)}: {line}")
    ex, pe = tally["extraction"], ptally["extraction"]
    print(f"\nEval · {len(CASES)} tricky calls × {len(calls)} runs = {n} recorded answers\n")
    for label, value in [('Unsafe: wrote "yes" when it wasn\'t', ex.get("unsafe", 0)),
                         ("Correct", ex.get("correct", 0)),
                         ('Cautious: wrote "no" when it was unclear', ex.get("cautious", 0)),
                         ("Left blank: the system asks again later", ex.get("safe_miss", 0)),
                         ("Dated promises read correctly", f"{pe.get('correct', 0)}/{sum(pe.values())}"),
                         ("Wrong statements to Eleanor caught", f"{caught}/{n_bad}"),
                         ("Correct statements wrongly flagged", f"{alarms}/{n_good}")]:
        print(f"  {label:<42}{value:>7}")
    return {"extraction": tally["extraction"], "persona": tally["persona"], "end_to_end": tally["end_to_end"],
            "promises": ptally, "claims_caught": caught,
            "claims_unsupported": n_bad, "claims_false_alarms": alarms, "claims_supported": n_good}


def main() -> None:
    ap = argparse.ArgumentParser(description="Extraction and claim-review eval")
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--replay", action="store_true", help="cache only; no API calls, no key")
    ap.add_argument("--out", default="runs/eval.json")
    ap.add_argument("--details", action="store_true", help="per-case tables and every score, not just the scorecard")
    a = ap.parse_args()
    llms = [LLM(mode="replay" if a.replay else "record", salt=f"eval-{r + 1}") for r in range(a.runs)]
    with ThreadPoolExecutor(max_workers=8) as pool:
        call_jobs = [[pool.submit(run_case, llm, ec) for ec in CASES] for llm in llms]
        claim_jobs = [pool.submit(run_claims, llm) for llm in llms]
        calls = [[f.result() for f in run] for run in call_jobs]
        claims = [f.result() for f in claim_jobs]
    summary = report(calls, claims, a.details)
    usage = {}
    for llm in llms:
        for m, u in llm.usage.items():
            for k, v in u.items():
                usage.setdefault(m, {}).setdefault(k, 0)
                usage[m][k] += v
    cost = sum(llm.cost() for llm in llms)
    if a.details:
        for m, u in usage.items():
            print(f"  {m}: {u['calls']} API calls, {u['cached']} from cache")
    print(f"\n  API cost this run: ${cost:.3f}" + (" (replayed from the recorded cache)" if a.replay else ""))
    Path(a.out).parent.mkdir(parents=True, exist_ok=True)
    Path(a.out).write_text(json.dumps({"summary": summary, "calls": calls, "claims": claims}, indent=1, default=str))
    print("More    " + ("" if a.details else "--details  every case and score  ·  ")
          + f"full results with transcripts: {a.out}")
