# Writeup: automating DME coordination for Eleanor's wheelchair

## Sequencing: what I built, and how I decided

Four of the brief's five failure modes are the same failure: **time passes and nobody notices.**
A supplier says yes and goes quiet, a request falls in a hole, a patient stops answering. A care
advocate's real skill is noticing, so the heart of this system is **a ledger of promises with
deadlines, and a loop that checks it**, not the phone call. Calls are where promises get made;
the ledger is how they get kept.

So I built the whole loop, with depth in two places: the calls themselves (real conversations whose
output is verified) and an eval of them. The order:

1. **Rules, from sources** ([RULES.md](RULES.md)): a valid written order, K0001 coverage, the claim
   modifier, what Eleanor pays. Where the sources didn't settle something (e.g. a supplier that takes
   assignment only for month one), I raised it as a business decision rather than invent a rule.
2. **The engine, on a scripted world**: state, a business-hours clock, the promise ledger, a planner
   that's a pure function of the case. All five failure modes are scripted into one 14-day case.
3. **Calls as real Claude conversations, behind the same interface.** The engine can't tell a scripted
   call from a live one, which is what keeps the whole thing testable.
4. **Talking to Eleanor**: the riskiest place for a model, because it's said out loud, to a
   72-year-old, about money.
5. **An eval**, because a run that looks right proves little: the first live patient run found four
   bugs no scripted test could, since scripts only say what I expected.

## Where AI sits, and where I kept it out

The rule: **the model talks and reads; code decides what's true and what happens next.**

| The model does | Code does |
|---|---|
| Holds the conversation (Sonnet) | Decides whom to call, when, and why (the planner) |
| Turns the transcript into facts and promises (Sonnet, structured output) | Accepts a fact only if its quote appears in the other person's words; rejects unknown keys |
| Notes a promise's timing words ("by Thursday") | Turns them into a deadline; rejects hedges ("maybe next week?") |
| Words messages to Eleanor plainly (Sonnet) | Writes the facts and the cost sentence; checks each number, date and phone number she hears; falls back to a template |
| Plays the other side in simulation (Haiku) | Decides who picks up and what they know (the script) |
| Judges, in the eval and in claim review (Opus, a different model from the one graded) | Checks the order (R1), supplier eligibility, the claim code and modifier; escalates |

Medical necessity stays with the doctor: if the office says the chart doesn't document it, the case
goes to a person (R2). Every escalation cites a rule. Patient-side needs (a question, confusion about
cost, a statement the checks flagged) **queue a task for a person while coordination continues**.
Rule, money and dispute problems **stop the case**. A case with an open task is never marked done.

## Technology & architecture

Python 3.11, uv, pydantic, the Anthropic SDK. **No agent framework**: the loop is about 400 lines, and
its value is that the state machine is visible and testable. A framework would hide exactly the
part worth reading.

```
inbound events (faxes, delivery reports)
        |
reconcile promises (kept / missed) -> plan next actions (pure function of the case)
        |
execute: call | select or drop supplier | queue task | escalate | close
        |
World interface:  ScriptedWorld (the truth)  |  LLMWorld (conversation -> extract -> verify)
        |
jump the simulated clock to the next deadline, retry or event
```

- **State:** append-only facts, each with source and quote. A promise is kept only by a fact
  learned *after* it was made.
- **Models:** Sonnet 5.5 where judgment matters (calling, extraction, drafting), Haiku 5.5 for cheap
  simulated people, Opus 5.5 as an independent judge.
- **Record/replay cache** keyed by request hash. These models take no sampling parameters, so the
  cache is what makes runs reproducible and lets reviewers replay with no key. A fresh run of the
  case costs about $0.25; the whole build, under $3.
- **Eval:** 12 adversarial calls ("maybe Friday", a misheard ZIP, "billing will check", a patient
  who stays confused…) × 3 runs. An Opus judge, shown only the transcript, labels what was actually
  said. That separates "the simulation drifted" from "we recorded it wrong", and grades direction:
  a false "no" costs a call; a false "yes" is unsafe. It found 6 real problems. Final: **0 unsafe of
  93 recorded values; 36/36 dated promises; claim review 18/18 caught, 0/15 false alarms.**

## The cut list

- **Voice.** Calls are text: the hard part is what happens *between* calls. Audio comes next.
- **Fax and portal ingestion.** Orders arrive as structured events. The order check is real; OCR is not.
- **Persistence, many cases, a task inbox.** One case in memory, JSON out. A person closes tasks
  outside the system.
- **Geocoding and the fee schedule.** Mocked and labelled `MOCK`.
- **Rules I couldn't verify** (the 2026 face-to-face list, rental modifiers): documented, not enforced.
- **Caller identity.** The caller says it's "Eleanor's care team". In 2 of 6 eval calls the simulated
  office refused an unnamed automated caller, and real offices will too. I documented it rather than
  invent an organization.
- **Claim review in live calls.** Built and measured, not yet wired in.
- Parallel supplier calls, non-covered (ABN) paths, Medigap: not needed for Eleanor's case.

## What's next

**One more day: make the numbers trustworthy before adding anything.**
1. A held-out eval set written by someone else, and 10+ runs. The current cases are the ones I fixed
   against, so today's scores are optimistic.
2. Wire claim review into patient calls, as a queued task.
3. Caller identity: a real organization name and a callback line a person answers. Also stop the
   caller from offering "anything else to pass along?", which creates work for people.

**Two weeks: from one case to a desk of them.**
1. Real telephony on supplier screening first: the highest volume and lowest risk, and it tests
   latency and phone menus.
2. Persistence and a scheduler for many concurrent cases, plus a task inbox for the care advocate.
3. Fax ingestion with OCR, feeding the existing order check.
4. Shadow mode: run next to care advocates on real cases and measure where the system's decisions
   differ. That's the only honest measure of "comes back to a human only when it has to."

**Why this order:** measure first, then make the patient-facing parts safe, then scale. Each step is
gated by the numbers from the one before it.
