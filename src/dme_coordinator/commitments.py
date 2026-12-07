"""Commitment tracker: turns "they said they would" into "did they, by when".

Every failure mode in the brief has the same shape: someone promised something
(deliver Thursday, sign the order, call back) and then nothing happened. So every
promise gets a deadline and a fact that proves it was kept. `reconcile` is called
on every step of the case loop and reports each promise once, at the moment it
becomes missed. Deciding what to do about it is the policy's job, not this module's.
"""

from datetime import datetime

from .models import Case, Commitment


def promise(case: Case, party: str, what: str, fulfilled_by: str, due: datetime,
            source: str = "") -> Commitment:
    c = Commitment(id=len(case.commitments) + 1, party=party, what=what, fulfilled_by=fulfilled_by,
                   due=due, created_at=case.now, after_fact=len(case.facts), source=source)
    case.commitments.append(c)
    if source == "policy":  # they gave no date; we hold them to one anyway
        msg = f"no date given; policy deadline for {party} to {what}: {due:%a %b %d %H:%M}"
    else:
        msg = f"{party} promised to {what} by {due:%a %b %d %H:%M}"
    case.log("promise", msg, commitment=c.id)
    return c


def _kept(case: Case, c: Commitment) -> bool:
    return any(
        f.subject == c.party and f.key == c.fulfilled_by and f.value and f.at <= c.due
        for f in case.facts[c.after_fact:]
    )


def reconcile(case: Case) -> list[Commitment]:
    """Settle open promises against the facts. Returns the ones that just became missed."""
    newly_missed = []
    for c in case.commitments:
        if c.status != "open":
            continue
        if _kept(case, c):
            c.status = "kept"
            case.log("promise_kept", f"{c.party} kept promise: {c.what}", commitment=c.id)
        elif case.now > c.due:
            c.status = "missed"
            newly_missed.append(c)
            case.log("promise_missed", f"{c.party} missed promise: {c.what}", commitment=c.id)
    return newly_missed


def next_deadline(case: Case) -> datetime | None:
    """Earliest deadline among open promises: the next moment the loop must wake up."""
    dues = [c.due for c in case.commitments if c.status == "open"]
    return min(dues) if dues else None
