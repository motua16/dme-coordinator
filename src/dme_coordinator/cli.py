"""Run Eleanor's case and print what happened, in simulated time.

    uv run dme-coordinator                    # scripted world: no LLM, no key
    uv run dme-coordinator --llm --replay     # every answered call is a Claude conversation, from the recorded cache
    add --details to either for everything behind the summary
"""

import argparse
import json
from datetime import datetime, timedelta
from pathlib import Path

from .engine import run
from .intake import eleanor_case
from .rules import SUPPLIER_QUESTIONS
from .scenario import eleanor_world

START = datetime(2026, 12, 8, 21, 0)  # Tuesday 9pm: intake done, the care advocate has gone home
SHOWN = {"intake", "action", "call", "inbound", "promise", "promise_kept", "promise_missed",
         "order_invalid", "order_valid", "escalation", "human_task", "rejected"}

OK, BAD, TASK, STOP = "✔", "✖", "●", "■"
RULED_OUT = {"taking_new_medicare_patients": "not taking new Medicare patients",
             "k0001_available": "no standard wheelchair available",
             "delivers_to_patient_zip": "doesn't deliver to her ZIP",
             "accepts_assignment": "won't take Medicare's price every month"}
TOLD = {"case_started": "the case has started", "supplier_found": "supplier found, and what she'll pay",
        "delivery_scheduled": "delivery date", "delivered": "chair delivered"}
TASKS = {"OPS.patient_requested_human": "Eleanor has a question for the care team",
         "OPS.patient_confused_about_cost": "Eleanor is still unsure what she'll pay"}


def _name(case, party: str) -> str:
    if party == "pcp":
        return "Dr. Chen's office"
    if party == "patient":
        return "Eleanor"
    return next((s.name for s in case.suppliers if f"supplier:{s.id}" == party), party)


def _not_stored(note: str) -> str:
    if "vague timing" in note:
        return "a promise with no date in it" + (f" ({note.split('vague timing ')[1].split(';')[0]})")
    if "evidence not found" in note:
        return "a fact whose quote isn't in their words"
    return note


def key_moments(case) -> list[tuple[datetime, str, str]]:
    """The events a reviewer needs, in plain words, in the order they happened."""
    out, missed_tries = [], {}

    def add(at, mark, text):
        out.append((at, mark, text))

    for e in case.events:
        d = e.data
        if e.kind == "call":
            party, src = d["party"], d["source"]
            facts = [f for f in case.facts if f.source == src]
            if d["reached"]:
                for f in facts:
                    if f.key in SUPPLIER_QUESTIONS and f.value is False:
                        add(e.at, BAD, f"{_name(case, party)} ruled out: {RULED_OUT[f.key]}")
                    elif f.key == "order_request_received" and f.value is False:
                        add(e.at, BAD, "Dr. Chen's office can't find our request for the order")
                    elif f.key == "delivery_scheduled" and f.value is True:
                        due = next((c.due for c in case.commitments if c.party == party
                                    and c.fulfilled_by == "delivered"), None)
                        add(e.at, OK, f"{_name(case, party)} booked the delivery"
                                      + (f" for {due:%a %b %d}" if due else ""))
                if party == "patient":
                    tries = missed_tries.pop(d["purpose"], 0) + 1
                    add(e.at, OK, f"Eleanor told: {TOLD[d['purpose']]}"
                                  + (f" (picked up on try {tries})" if tries > 1 else ""))
            elif party == "patient":
                missed_tries[d["purpose"]] = missed_tries.get(d["purpose"], 0) + 1
                if case.fact("patient", f"told_{d['purpose']}") and any(
                        f.key == f"told_{d['purpose']}" and f.source == "voicemail" and f.at == e.at for f in case.facts):
                    add(e.at, OK, f"Voicemail left for Eleanor: {TOLD[d['purpose']]}")
            elif any(f.subject == party and f.key == "dropped" and f.at == e.at for f in case.facts):
                add(e.at, BAD, f"{_name(case, party)} dropped: no answer 3 times")
        elif e.kind == "inbound" and d.get("inbound_kind") == "delivery_report":
            if any(f.source == d["source"] and f.key == "delivered" and f.value for f in case.facts):
                add(e.at, OK, f"Delivered by {_name(case, d['party'])}")
            claim = next((f for f in case.facts if f.subject == "case" and f.key == "claim_ok" and f.at == e.at), None)
            if claim and claim.value:
                hcpcs, mod = case.fact(d["party"], "claim_hcpcs"), case.fact(d["party"], "claim_modifier")
                add(e.at, OK, f"Bill checked: {hcpcs} + {mod}, matches the order")
        elif e.kind == "order_invalid":
            add(e.at, BAD, f"Order rejected: {e.msg}")
        elif e.kind == "order_valid":
            add(e.at, OK, "Signed order accepted")
        elif e.kind == "promise_missed":
            c = case.commitments[d["commitment"] - 1]
            add(e.at, BAD, f"Missed: {_name(case, c.party)} didn't {c.what[0].lower() + c.what[1:]}")
        elif e.kind == "action" and d.get("name") == "select_supplier":
            add(e.at, OK, f"Supplier chosen: {_name(case, d['target'])}")
        elif e.kind == "action" and d.get("name") == "drop_supplier":
            add(e.at, BAD, f"{_name(case, d['target'])} dropped: said yes, then went silent")
        elif e.kind == "action" and d.get("name") == "close_case":
            add(e.at, OK, "Case closed")
        elif e.kind == "human_task":
            add(e.at, TASK, f"Task for a person: {TASKS.get(d.get('rule'), e.msg)}")
        elif e.kind == "escalation" and d.get("rule") == "OPS.human_tasks_open":
            add(e.at, STOP, "Stopped: all work done, waiting for a person to handle the open tasks")
        elif e.kind == "escalation":
            add(e.at, STOP, f"Stopped for a person: {e.msg} [{d.get('rule')}]")
        elif e.kind == "rejected":
            add(e.at, BAD, f"AI reading not stored: {_not_stored(e.msg)}")
    return out


def print_key_moments(case) -> None:
    day = None
    for at, mark, text in key_moments(case):
        label = f"{at:%a %b %d}" if at.date() != day else ""
        day = at.date()
        print(f" {label:<10}  {at:%H:%M}  {mark} {text}")


def print_timeline(case, transcripts: bool = False) -> None:
    day = None
    for e in case.events:
        if e.kind not in SHOWN or (e.kind == "action" and e.data.get("name") in
                                   ("request_order", "nudge_pcp", "request_correction", "call_supplier",
                                    "hand_off", "follow_up_supplier", "update_patient")):
            continue  # the call line that follows says the same thing
        if e.at.date() != day:
            day = e.at.date()
            print(f"\n{e.at:%A %b %d}")
        print(f"  {e.at:%H:%M}  {e.kind:<15} {e.msg}")
        if transcripts and e.kind == "call" and e.data.get("transcript"):
            for line in e.data["transcript"].splitlines():
                print(f"{'':24}| {line}")


def result_lines(case) -> list[str]:
    calls = [e for e in case.events if e.kind == "call"]
    stats = (f"{len(calls)} calls ({sum(e.data['reached'] for e in calls)} answered) · "
             f"{len(case.commitments)} promises ({sum(c.status == 'kept' for c in case.commitments)} kept, "
             f"{sum(c.status == 'missed' for c in case.commitments)} missed)")
    stop = next((e for e in reversed(case.escalations) if e.blocking), None)
    if case.status == "done":
        head = "Done: wheelchair delivered, bill checked, Eleanor told."
    elif stop and stop.rule == "OPS.human_tasks_open":
        head = f"Waiting for a person: {len(case.open_tasks)} open task(s). Everything else is done."
    elif stop:
        head = f"Waiting for a person: {stop.reason} [{stop.rule}]"
    else:
        head = "Still open when the simulated time ran out."
    return [f"RESULT  {head}", f"        {stats}"]


def extraction_counts(world) -> tuple[int, int]:
    exact = sum(r.got_said == r.expected_said and r.got_promises == r.expected_promises for r in world.records)
    return exact, len(world.records)


def print_extraction_check(world) -> None:
    """Script (ground truth) vs what survived extraction + verification, per answered call."""
    print("\nWhat the AI wrote down vs the script, per answered call (DIFF shows expected, then got):")
    for r in world.records:
        ok = r.got_said == r.expected_said and r.got_promises == r.expected_promises
        print(f"  {'OK  ' if ok else 'DIFF'} {r.at:%a %H:%M} {r.party.split(':')[-1]:<32} {r.purpose:<16}"
              + ("" if ok else f" expected {r.expected_said} {r.expected_promises} got {r.got_said} {r.got_promises}"))
        for rej in r.rejected:
            print(f"{'':8}rejected: {rej}")
    exact, n = extraction_counts(world)
    print(f"  {exact}/{n} calls extracted exactly")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=30, help="simulated days to run")
    ap.add_argument("--out", type=Path, default=Path("runs/case.json"), help="where to write the final case state")
    ap.add_argument("--llm", action="store_true", help="every answered call (suppliers, PCP office, patient) is a real Claude conversation")
    ap.add_argument("--replay", action="store_true", help="with --llm: use recorded responses only, no API calls")
    ap.add_argument("--live", action="store_true", help="with --llm: ignore the cache, call Claude fresh")
    ap.add_argument("--details", action="store_true", help="everything behind the summary: every event, and with "
                    "--llm each call's text and what the AI wrote down vs the script")
    # Older, finer-grained flags: still accepted, not advertised (--details covers them).
    ap.add_argument("--timeline", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--transcripts", action="store_true", help=argparse.SUPPRESS)
    ap.add_argument("--extraction", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()

    case = eleanor_case(now=START)
    world = eleanor_world()
    llm = None
    if args.llm:
        from .llm import LLM
        from .llm_world import LLMWorld

        llm = LLM(mode="replay" if args.replay else "live" if args.live else "record")
        world = LLMWorld(world, llm)
    run(case, world, until=START + timedelta(days=args.days))

    mode = ("Claude run, replayed from the recorded cache (no API key)" if args.replay else
            "Claude run (live API calls)" if args.llm else "scripted run (no AI)")
    print(f"Eleanor's wheelchair · {mode} · simulated {START:%a %b %d %H:%M} → {case.now:%a %b %d %H:%M}\n")
    if not llm and (args.transcripts or args.extraction):
        print("Note: call text and the AI check exist only with --llm (try --llm --replay). "
              "Showing every event instead.\n")
    if args.details:
        args.timeline = True
        args.transcripts = args.extraction = bool(llm)
    if args.timeline or args.transcripts:
        print_timeline(case, args.transcripts)
    else:
        print_key_moments(case)
    print()
    for line in result_lines(case):
        print(line)
    if llm:
        exact, n = extraction_counts(world)
        print(f"AI      {exact} of {n} answered calls read exactly as scripted · API cost this run: ${llm.cost():.3f}")
        if args.extraction:
            print_extraction_check(world)
            for model, u in llm.usage.items():
                print(f"  {model}: {u['calls']} API calls, {u['cached']} from cache, {u['in']} in / {u['out']} out tokens")
    more = (["--details  every event, each call's text, and what the AI wrote down vs the script"] if llm else
            ["--details  every event", "--llm --replay  the same case with real AI conversations, no key"])
    print("More    " + "  ·  ".join(more))
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(case.model_dump(mode="json"), indent=2))
    print(f"        Full case state (every fact with its quote): {args.out}")
