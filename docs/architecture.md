# Design and architecture

A chat app that answers airport questions from public data. This page explains how the parts fit together and
why: [where AI is used](#where-ai-is-used), [how airports are scored](#scoring-in-short) and the
[main trade-offs](#main-trade-offs). Setup is in the [README](../README.md), JSON shapes are in
[api-contract.md](api-contract.md), and the limits of each answer are in
[feasibility-and-limitations.md](feasibility-and-limitations.md).

## The main idea

**The model chooses and words; Python calculates.** A language model can state a wrong figure confidently, so it
never produces one here. It picks an analysis from a fixed list, and later writes a sentence or two about a
result that already exists. Every figure comes from a query and arithmetic that can be tested and repeated.

## Where AI is used

| Part | Done by |
|---|---|
| Understanding the question and follow-ups | Gemini, which fills in a fixed plan |
| Choosing airports, period and options | Gemini proposes, Python checks or asks back |
| Downloading, checking and querying data | Python and SQL |
| Scores, rankings, rates and forecasts | Python, with fixed formulas |
| The main sentences of an answer, with every figure | Python |
| One or two sentences on how to read the result | Gemini, checked by Python |

## Scoring in short

Airports with at least 10,000 departing passengers a year get a score from 0 to 100. Four indicators
count 25% each: passenger growth, seats filled, FAA forecast growth and delayed departures. Each is scaled between
fixed bounds. An airport with a missing indicator gets no score, never a zero. Each place is also shown as a
range, found by doubling one weight at a time.

The score measures **pressure on an airport, not profit**. Profit would need construction costs, revenue and
terminal capacity, which the public sources here do not contain.

Next to the score, and never mixed with it, is a **scenario: how large a project the airport fees of extra
passengers could repay**. It uses the FAA forecast and four assumptions the analyst can change. It gives an upper
limit to compare with a real project cost.

California, Alaska or all loaded states can be ranked in the same way. The bounds, worked examples and the 2025
result are in [scoring-policy.md](scoring-policy.md).

## One question, step by step

```mermaid
flowchart LR
  Q[Question] --> C[Resolve context]
  C --> P[Plan<br/>Gemini]
  P --> S[Check scope]
  S --> K[Calculate<br/>Python and SQL]
  K --> W[Word<br/>Gemini]
  W --> V[Check answer]
  V -->|rejected once| W
  V --> A[Answer]
  S -->|something is missing| A
```

| Step | What happens | If it fails |
|---|---|---|
| Resolve context | Finds the current data snapshot and the previous plan of the conversation | No data: says so |
| Plan | Gemini fills in a `Plan`: analysis, airports, period and options. Anything outside the schema is refused | Tries the fallback model, then offers the example questions |
| Check scope | Turns names into airport codes; checks ranges and missing parts | Asks one question back and keeps the plan, so a short reply is enough |
| Calculate | Runs one analysis on one snapshot | A clear message, for example which months are loaded |
| Word | Gemini adds one or two sentences without figures | The calculated summary is shown alone |
| Check answer | Rejects figures, trends, rankings and causes the model wrote itself | One retry, then the calculated summary alone |

A direct request (`tool_request` in the API, or an example question without Gemini) starts with a ready plan
and skips both model steps. It passes through the same checks.

## Layers

Dependencies point inwards only, and `tests/unit/test_architecture.py` checks it.

| Layer | Knows about | Does not know about |
|---|---|---|
| `domain` | Data shapes, metric arithmetic, scoring | Databases, web, models |
| `application` | The analyses, and the interfaces they need (`ports.py`) | How those interfaces are built |
| `infrastructure` | PostgreSQL, downloads, Gemini, Langfuse | The workflow |
| `agent` | The workflow, prompts, answer checks | SQL |
| `presentation` | HTTP endpoints | Calculations |

`bootstrap.py` is the only place that connects concrete parts.

## Data

- **Snapshots.** Each load publishes a named snapshot of the files it used, identified by their content. An
  answer reads one snapshot only, so it can be repeated later. Loading the same files again changes nothing.
- **Rejected rows are kept apart.** A row with a fractional count, an invalid flag or a duplicate key goes to
  `raw.quarantine`; it is neither repaired nor dropped silently.
- **State filters are part of the identity.** On-Time files are cut down to the loaded states, and that list is
  stored with the file. Data loaded for some states never counts as coverage for another.
- **What a snapshot does not cover.** Airport names and the hand-checked legal limits are shared by all snapshots,
  so a later load can change them in an old answer that is run again.

## Query tables

Free-form Text-to-SQL was rejected: a wrong join gives a believable wrong number. Instead, the model picks names
from a registry in `application/query.py`, and a compiler builds one `SELECT`.

1. A name that is not in the registry cannot become SQL.
2. Values are always bound parameters.
3. The snapshot filter and a row limit are always present.
4. The database account `airport_query` can read three views and nothing else, for at most 3 seconds per query (20 in the cloud).

The last point holds even if the first three had a bug.

## Forecast

Models are fitted offline by `scripts/forecast.py`, which backtests them, chooses one and publishes the
result. The most accurate model wins, unless a simpler one is within half a percentage point. The chat only reads it, so a question never waits for a model to be fitted and everyone sees the same
forecast.

## Running and failing

- Questions of one conversation run one after another, because a follow-up reads what the previous one left.
  Different conversations run in parallel.
- Every step is stored as an event and streamed to the page. A browser that reconnects continues where it
  stopped.
- Each server sends a heartbeat. Questions of a server that has gone silent are marked as failed; questions of a
  live server are left alone.
- Model calls have time limits per call and per question, and a fallback model.
- Langfuse is optional. With keys set, a question is one trace; a tracing problem never affects an answer.

## Security

- The database accounts for reading cannot write, and cannot read conversations.
- User text is passed to the model as marked data. Even if an instruction hidden in it worked, the model can
  only choose another analysis: it has no SQL, no tools and no way to place a figure in the answer.
- Keys live only in `.env`, which is not in git.
- **Not included:** user accounts and rate limits per user. The live version is a demonstration: anyone with the link
  can use it and its model quota. Both are needed before real use.

## Main trade-offs

| Choice | Gain | Cost |
|---|---|---|
| Fixed analyses and a query registry | Figures can be trusted and tested | Some reasonable questions get "not supported" |
| No figures in the model's text | It cannot contradict the table | The wording is plain |
| PostgreSQL for data, runs and events | One system to run | Not meant for very large data |
| Fee scenario instead of a profit figure | Speaks to the investment question without invented costs | It is not a return on investment |
| Voice in the browser only | No audio passes through this app | Depends on the browser, and some use their own online service |
| A live demo on free cloud plans | Can be tried without installing | Slower, starts up after a break, and has no login |
| Forecasts published offline | Fast and repeatable | Someone must run the script after new data |
