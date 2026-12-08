"""Run Eleanor's case and print what happened, in simulated time.

    uv run dme-coordinator                    # scripted world: no LLM, no key
    uv run dme-coordinator --llm              # every answered call is a real Claude conversation
    uv run dme-coordinator --llm --replay     # same, from the recorded cache: no API calls, no key
    uv run dme-coordinator --llm --transcripts
"""

import argparse
import json
from datetime import datetime, timedelta
from pathlib import Path

from .engine import run
from .intake import eleanor_case
from .scenario import eleanor_world

START = datetime(2026, 12, 8, 21, 0)  # Tuesday 9pm: intake done, the care advocate has gone home
SHOWN = {"intake", "action", "call", "inbound", "promise", "promise_kept", "promise_missed",
         "order_invalid", "order_valid", "escalation", "human_task", "rejected"}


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


def print_summary(case) -> None:
    print("\n" + "=" * 72)
    print(f"Status: {case.status}   simulated time: {case.events[0].at:%a %b %d %H:%M} -> {case.now:%a %b %d %H:%M}")
    calls = [e for e in case.events if e.kind == "call"]
    print(f"Calls: {len(calls)} ({sum(e.data['reached'] for e in calls)} answered)   "
          f"promises: {len(case.commitments)} "
          f"({sum(c.status == 'kept' for c in case.commitments)} kept, "
          f"{sum(c.status == 'missed' for c in case.commitments)} missed)")
    for esc in case.escalations:
        kind = "NEEDS HUMAN (case stopped)" if esc.blocking else "HUMAN TASK (case kept going)"
        print(f"{kind} {esc.at:%a %H:%M} [{esc.rule}]: {esc.reason}")


def print_extraction_check(world) -> None:
    """Script (ground truth) vs what survived extraction + verification, per answered call."""
    print("\nExtraction vs ground truth (answered LLM calls):")
    exact = 0
    for r in world.records:
        ok = r.got_said == r.expected_said and r.got_promises == r.expected_promises
        exact += ok
        print(f"  {'OK  ' if ok else 'DIFF'} {r.at:%a %H:%M} {r.party.split(':')[-1]:<32} {r.purpose:<16}"
              + ("" if ok else f" expected {r.expected_said} {r.expected_promises} got {r.got_said} {r.got_promises}"))
        for rej in r.rejected:
            print(f"{'':8}rejected: {rej}")
    print(f"  {exact}/{len(world.records)} calls extracted exactly")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=30, help="simulated days to run")
    ap.add_argument("--out", type=Path, default=Path("runs/case.json"), help="where to write the final case state")
    ap.add_argument("--llm", action="store_true", help="every answered call (suppliers, PCP office, patient) is a real Claude conversation")
    ap.add_argument("--replay", action="store_true", help="with --llm: use recorded responses only, no API calls")
    ap.add_argument("--live", action="store_true", help="with --llm: ignore the cache, call Claude fresh")
    ap.add_argument("--transcripts", action="store_true", help="print call transcripts")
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
    print_timeline(case, args.transcripts)
    print_summary(case)
    if llm:
        print_extraction_check(world)
        for model, u in llm.usage.items():
            print(f"  {model}: {u['calls']} API calls, {u['cached']} from cache, {u['in']} in / {u['out']} out tokens")
        print(f"  API cost this run: ${llm.cost():.3f} (cached responses cost nothing)")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(case.model_dump(mode="json"), indent=2))
    print(f"Full case state (facts with evidence, promises, events): {args.out}")
