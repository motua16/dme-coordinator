"""Failure drills: break one party in the demo story and show where the case stops.

    uv run python scripts/drills.py

Scripted world only: no API key, deterministic.
"""

from datetime import timedelta

from dme_coordinator.cli import START
from dme_coordinator.engine import run
from dme_coordinator.intake import eleanor_case
from dme_coordinator.scenario import answer, eleanor_world, no_answer
from dme_coordinator.world import Promised

LATER = Promised(what="send the signed written order", fulfilled_by="order_received", due_business_days=1)


def chart_lacks_need(w):
    w.pcp[0] = answer(said={"coverage_criteria_documented": False})


def pcp_promises_but_never_faxes(w):
    w.pcp[1:] = [answer(promised=[LATER]) for _ in range(5)]


def pcp_silent_after_day_1(w):
    w.pcp[1:] = []


def pcp_silent_after_wrong_fax(w):
    w.pcp[2:] = []


def no_supplier_answers(w):
    w.suppliers.clear()


def supplier_bills_ga_not_kx(w):
    report = w.suppliers["supplier:lincoln-park-dme-services"][1].later[0]
    next(s for s in report.said if s.key == "claim_modifier").value = "GA"


def patient_never_picks_up(w):
    w.patient[:] = [no_answer()] * 20


DRILLS = [None, chart_lacks_need, pcp_promises_but_never_faxes, pcp_silent_after_day_1,
          pcp_silent_after_wrong_fax, no_supplier_answers, supplier_bills_ga_not_kx,
          patient_never_picks_up]

if __name__ == "__main__":
    print("Each line breaks one party in the demo story on purpose. The case should stop for a person,\n"
          "naming the rule that requires one.\n")
    print(f"{'what was broken':<30} {'status':<12} where it stopped, and why")
    for change in DRILLS:
        world = eleanor_world()
        if change:
            change(world)
        case = run(eleanor_case(now=START), world, until=START + timedelta(days=30))
        stop = next((e for e in case.escalations if e.blocking), None)
        name = change.__name__.replace("_", " ") if change else "none (the demo story)"
        where = f"{stop.at:%a %b %d %H:%M}  {stop.rule}: {stop.reason}" if stop else f"{case.now:%a %b %d %H:%M}"
        print(f"{name:<30} {case.status:<12} {where}")
