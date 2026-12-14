# DME back-end coordination: Eleanor's wheelchair, with the care advocate asleep

A prototype that works Eleanor Martinez's case (standard manual wheelchair, K0001, Original Medicare
Part B) from intake to delivery. It calls suppliers, chases and checks the doctor's written order,
hands off to a supplier, keeps Eleanor informed, and checks the claim. It comes back to a person
only under a written rule ([RULES.md](RULES.md)).

The design and its reasons are in [WRITEUP.md](WRITEUP.md).

## Run the demo

Needs Python 3.11+ and [uv](https://docs.astral.sh/uv/).

```bash
uv sync

# 1. The whole case on a scripted world. No LLM, no key, under a second.
uv run dme-coordinator

# 2. The same case where every answered call is a real Claude conversation, replayed from the
#    recorded responses in cache/. No API key and no API calls; it reproduces the recorded run exactly.
uv run dme-coordinator --llm --replay

# 3. The extraction eval (12 tricky calls x 3 runs, plus claim review), replayed the same way
uv run dme-eval --replay

# 4. Failure drills: break one party (silent doctor's office, no supplier, ...) and see where the case stops
uv run python scripts/drills.py

# Tests (126), no key needed
uv run pytest -q
```

Each command prints a short summary. For more detail:

| Add | To see |
|---|---|
| `--timeline` | every event, not just the key moments |
| `--transcripts` | every event plus the text of each call (with `--llm`) |
| `--extraction` | what the AI wrote down after each call vs the script (with `--llm`) |
| `--details` | every eval case and score (with `dme-eval`) |

In the summaries, ✔ is progress, ✖ is a problem the system caught, ● is a task queued for a person
while the case keeps going, and ■ means the case stopped for a person.

To make fresh Claude calls, put a key in `.env` (`cp .env.example .env`). Then:

```bash
uv run dme-coordinator --llm          # uses the cache where the request is identical; calls Claude otherwise
uv run dme-coordinator --llm --live   # ignores the cache: new conversations, about $0.25
```

A live run is a new sample. The simulated people may phrase things differently, so the path can
differ from the recorded one. Replay exists so a reviewer sees exactly the run described here.

`scripts/verify.sh` runs all of the no-key checks above in one command.

## What you'll see

The simulated world puts every failure mode from the brief into one case. The timeline runs in
simulated time, Tue Dec 8 21:00 to Tue Dec 22.

| Failure mode in the brief | What happens in the run | What the system does |
|---|---|---|
| Supplier can't serve her | Northside: not taking new Medicare patients. Halsted: doesn't deliver to 60625. Belmont: no answer | Screens each on 4 questions; disqualifies or retries; moves to the next-nearest |
| Supplier says yes, then goes silent | Prairie State says yes, promises a delivery date, misses it, then misses the follow-up | Every promise gets a deadline; one follow-up; second miss → dropped, next supplier |
| Request falls in a hole | Doctor's office misses its date and then says "we can't find the request" | Deadline passes → nudge call → new promise |
| Order is wrong | The fax is for a K0003 lightweight wheelchair | Order checked against the written-order rules (R1); correction requested |
| Patient goes quiet / confused | No answer 3 times; asks a question nobody can answer automatically | Retries every 3 business hours; the question is queued for a person while the case keeps going |

Each call in `--llm` mode is a real conversation. Sonnet places the call, and Haiku plays the
receptionist, the office or Eleanor from the scripted truth. Sonnet then extracts facts and
promises, and **code verifies them**: each fact must quote the other person's words, and each
deadline is computed by code. The `AI` line at the end says how many calls were read exactly as
scripted; `--extraction` shows each call's differences (the 2 in the recorded run are a correct extra
fact: Eleanor asked to have a question passed on).

How the runs end:
- **Scripted run:** `Status: done`. Delivered, claim checked (K0001 + KX), Eleanor informed.
- **LLM run:** delivered and checked as well, but it ends `needs_human`. On Wednesday and again on
  Friday, Eleanor asked a question only a person can answer. Each was queued as its own task, naming
  the call it came from; the case kept going, and a case is never marked done while a task is open.

The full case state (every fact with its source and quote, every promise, every event) is written
to `runs/case.json` (choose another file with `--out`).

## What's mocked, and what's real

| Real | Mocked (marked `MOCK` in the code) |
|---|---|
| Claude calls (Sonnet 5.5 caller and extractor, Haiku 5.5 simulated people, Opus 5.5 judge) | The phone: calls are text conversations, not audio |
| The supplier directory, as given | Who picks up and what each person knows: a script, `scenario.py` |
| Medicare rules, with sources ([RULES.md](RULES.md)) | Faxes and the delivery report: arrive as structured events |
| The commitment tracker, planner, order and claim checks | Supplier coordinates (hand-derived from the Chicago grid; no geocoding API) |
| Business-hours clock (simulated) | K0001 monthly approved amount ($30; Illinois fee schedule not read) |
| | Eleanor's DOB, phone and Medicare number; Dr. Chen's NPI; the care team's phone and fax |

## Repo map

```
src/dme_coordinator/
  engine.py        the loop: reconcile promises -> plan next actions -> execute -> jump the clock
  commitments.py   promises with deadlines; kept only by a fact learned after the promise
  rules.py         Medicare rules as code: written-order check, supplier verdict, claim modifier, cost
  calls.py         one call: conversation, structured extraction, verification
  llm_world.py     calls as Claude conversations; prompts for the caller and the simulated people
  patient.py       what Eleanor is told: fact sheet, checked draft, number check, claim review
  scenario.py      the scripted world (ground truth for the demo)
  evals.py         the eval
  llm.py           thin Anthropic SDK wrapper + record/replay cache
RULES.md           every rule the system enforces, with sources, and every escalation rule
cache/llm/         recorded Claude responses (lets the demo and eval replay with no key)
```
