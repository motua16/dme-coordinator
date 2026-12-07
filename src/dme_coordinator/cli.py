"""Run Eleanor's case and print what happened, in simulated time.

    uv run dme-coordinator            # scripted world (no LLM)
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
         "order_invalid", "order_valid", "escalation"}


def print_timeline(case) -> None:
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


def print_summary(case) -> None:
    print("\n" + "=" * 72)
    print(f"Status: {case.status}   simulated time: {case.events[0].at:%a %b %d %H:%M} -> {case.now:%a %b %d %H:%M}")
    calls = [e for e in case.events if e.kind == "call"]
    print(f"Calls: {len(calls)} ({sum(e.data['reached'] for e in calls)} answered)   "
          f"promises: {len(case.commitments)} "
          f"({sum(c.status == 'kept' for c in case.commitments)} kept, "
          f"{sum(c.status == 'missed' for c in case.commitments)} missed)")
    for esc in case.escalations:
        print(f"NEEDS HUMAN [{esc.rule}]: {esc.reason}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--days", type=int, default=30, help="simulated days to run")
    ap.add_argument("--out", type=Path, default=Path("runs/case.json"), help="where to write the final case state")
    args = ap.parse_args()

    case = eleanor_case(now=START)
    run(case, eleanor_world(), until=START + timedelta(days=args.days))
    print_timeline(case)
    print_summary(case)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(case.model_dump(mode="json"), indent=2))
    print(f"Full case state (facts with evidence, promises, events): {args.out}")
