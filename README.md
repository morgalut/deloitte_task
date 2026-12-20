# Airport Investment Intelligence

A chat app for an airport investment analyst. It answers questions about US airports from public aviation
data and shows, for every answer, the airports and period covered, the assumptions, the limitations and the
sources.

- **Try it:** <https://airport-intelligence-app.web.app>. After a break the first answer takes about a minute longer.
- **Install it:** four commands with Docker, see [Run it locally](#run-it-locally).
- **Design document:** [docs/architecture.md](docs/architecture.md), with the full scoring method in
  [docs/scoring-policy.md](docs/scoring-policy.md).

## How it meets the assignment

| Asked for | Where |
|---|---|
| Public APIs for airport and aviation data | [Data](#data): BTS, FAA, DataSF and NOAA |
| Ranking or comparison by a defined KPI, with deterministic scoring | [Screening score](#screening-score-screen-v1), calculated in Python |
| Clear reasoning | Every answer shows its figures, assumptions, limitations and sources; a ranking also shows the points behind each score |
| Follow-up questions | In the same chat, for example "why is it first?" |
| Chat interface, voice as a bonus | `frontend/`, with "Speak" and "Read aloud" |
| Assumptions, uncertainty and scope | [Assumptions and uncertainty](#assumptions-and-uncertainty), [feasibility and limitations](docs/feasibility-and-limitations.md) |
| Design document: scoring | [Scoring in short](docs/architecture.md#scoring-in-short), [scoring policy](docs/scoring-policy.md) |
| Design document: key trade-offs | [Main trade-offs](docs/architecture.md#main-trade-offs) |
| Design document: where and how AI is used | [Where AI is used](docs/architecture.md#where-ai-is-used) |

**"Most profitable" is answered only in part.** Public data shows where traffic presses on an airport and how large a
project passenger fees could repay. It does not show construction cost, revenue or terminal capacity, so the app
gives no profit figure and says why.

## What it answers

| Example question | What the app calculates |
|---|---|
| What is the percentage of long haul flights out of Anchorage airport? | Share of departures flying 3,000+ miles, for passenger, cargo and all services, with 2,500 and 3,500 mile alternatives |
| Compare LA and Santa Ana airport congestion levels. | Delay and cancellation rates over the same period and definitions, plus legal traffic limits |
| Which airports in New England are strong candidates for terminal expansion? | A pressure screening score per airport, how it is built, which evidence is missing, and how large a project the fees of extra passengers could repay. Also for California, Alaska or all loaded states |
| What is the unmet flight demand in SFO airport and why? | Scheduled flights not flown, seats filled, reported delay causes, and why latent demand cannot be measured |
| Forecast SFO passengers for the next 12 months. | Monthly passengers with an 80% range, the model chosen by backtesting, and its past error. SFO only |
| Which New England airports had the highest share of delayed departures? | A table of traffic, routes or delays by airport, state, month or destination, for named airports, a state or a region |

Follow-up questions keep the context, for example "what about 2500 miles?", "why is it first?" or "same period, add BOS".

Answers show the main table and chart, plus extra tables where they help, each with its own title: for
example SNA's legal passenger caps, the New England airports that could not be fully scored, or SFO's
reported delay causes and cancellation reasons.

**New session:** the button at the top starts an empty conversation, so follow-ups no longer use earlier questions.
The earlier conversation stays in the database, but the page has no list to reopen it.

**Design:** a light and a dark theme, chosen by the setting of your system or browser.

**Voice:** "Speak" writes your words into the question box so you can check them before sending. "Read aloud" reads
an answer. Both use the browser's own features and are hidden where it has none.

More detail: [architecture](docs/architecture.md), [scoring policy](docs/scoring-policy.md),
[feasibility and limitations](docs/feasibility-and-limitations.md), [API contract](docs/api-contract.md).

## Design

```mermaid
flowchart LR
  UI["React chat page"] -->|REST + live events| API["FastAPI"]
  API --> Agent["LangGraph workflow"]
  Agent -->|1. understand the question| LLM["Gemini"]
  Agent -->|2. calculate| Calc["Python calculations"]
  Calc --> DB[("PostgreSQL snapshot")]
  Agent -->|3. word the answer| LLM
  Ingest["scripts/ingest.py"] -->|download, check, load| DB
  Forecast["scripts/forecast.py"] -->|backtest, publish| DB
  Sources["BTS, FAA, DataSF, NOAA"] --> Ingest
```

**The AI never calculates.** Gemini only does two things:
1. It turns the question into a small fixed plan: kind of question, airports, period, distance threshold,
   forecast length.
2. It writes one or two sentences explaining a result that has already been calculated.

Every number comes from Python code reading the database. The answer is the calculated summary, followed by
the model's explanation. A checker rejects the explanation if it contains a figure (also in words, such as
"three quarters"), a trend ("rose", "declined"), a ranking ("highest", "the majority"), a cause ("because",
"due to"), or a comparison word next to an airport or value from the result ("ANC is higher than ..."). The
model gets one retry; after that the page shows the calculated summary only and says why.

**Without Gemini** (no key, or the service is down) typed questions cannot be understood, but the example
questions and the distance control still work: they run the calculation directly. The API does the same with a
`tool_request`, see [Test the API with curl](#test-the-api-with-curl).

**Model calls are bounded.** The main model gets 4 seconds per call, then the fallback model gets up to 8;
all calls of one question share 28 seconds. A call that runs out of time is cut off, network connection
included. Each call writes a log line, and is recorded in Langfuse when its keys are set:

```text
09:40:52 INFO    airport_intel.agent.llm  llm call started   stage=plan model=gemini-3.5-flash-lite schema=Plan limit=4.0s prompt_chars=1852
09:40:53 INFO    airport_intel.agent.llm  llm call completed stage=plan model=gemini-3.5-flash-lite schema=Plan after=0.84s input_tokens=448 output_tokens=91
```

**Three database accounts.** Calculations read through `airport_reader`, which can only read the data
schemas (`raw`, `core`, `knowledge`, `analytics`) and cannot write anything or read conversations. The
owner account `airport` is used for migrations, the ingest, publishing forecasts, and saving runs and events.
`airport_query` is for the query tables below: it can read three views, nothing else, for at most 3 seconds (20 in the cloud).

**Several servers can share one database.** Each server sends a heartbeat every 15 seconds. At startup, and
on every heartbeat, a server marks as failed only unfinished runs whose server has been silent for 2 minutes.
Migration `0006` also assigns a database request order within conversations. A follow-up waits for every
earlier unfinished request in its conversation before reading context, including requests on another server.
Waiting requests yield their worker so other conversations can progress. No database lock is held during
model calls. Run `uv run alembic upgrade head` before starting an updated backend.

If saving an answer fails, the worker retries three times, then keeps the result for the heartbeat to retry.
After repeated result errors it saves a terminal failure instead, allowing the next question to proceed.
If the server exits before recovery, the existing dead-owner cleanup marks the unfinished request failed.

**A question goes through these steps**, each stored as an event and shown live in the page:
`request.started` → `plan.created` → `tool.started` → `tool.completed` → `answer.validated` → `request.completed`.

**Code layout**, with dependencies pointing inwards (checked by `tests/unit/test_architecture.py`):

| Folder | Contains |
|---|---|
| `src/airport_intel/domain/` | Data shapes, metric arithmetic, scoring policies. No outside libraries. |
| `src/airport_intel/application/` | The analyses: `long_haul.py`, `compare_airports.py`, `rank_airports.py`, `demand_analysis.py`, `forecast_view.py`; the models and backtest in `forecasting/`; query tables in `query.py` |
| `src/airport_intel/infrastructure/` | Source downloads, PostgreSQL queries, Gemini adapter and Langfuse tracing, run event store |
| `src/airport_intel/agent/` | LangGraph workflow, planner, prompts, answer checker |
| `src/airport_intel/presentation/api/` | One file per API endpoint |
| `src/airport_intel/main.py` | Starts the FastAPI app |
| `frontend/` | React + TypeScript chat page |

### Key decisions

- **Missing is never zero.** A value that is not reported stays empty and is labelled "Not available".
- **Counts first, ratios second.** Rates are sums divided by sums (for example passengers ÷ seats), never
  averages of averages.
- **One snapshot per answer.** Data is loaded as a versioned snapshot; every answer names it, and the same
  snapshot always gives the same answer.
- **The screening score is not an investment verdict.** It flags growth, full planes and delays. No public
  source here measures terminal capacity, so expansion feasibility is reported as "insufficient data".
- **Latent demand is not estimated.** Public records only show trips that happened; the SFO answer explains
  what data would be needed.

### Assumptions and uncertainty

| Topic | Assumption | How uncertain it is |
|---|---|---|
| "LA" | Means LAX, and the answer says so | Name another airport to change it |
| Long-haul | 3,000 miles or more, nonstop | No official definition: 2,500 and 3,500 miles are shown too |
| Congestion | Delays and cancellations | Crowding inside terminals is not measured |
| Expansion score | Four indicators, 25% each | An engineering choice: the rank range shows what other weights would change |
| Unmet demand | Not estimated, only related signals | Trips never booked leave no record |
| Project size | $4.50 fee, 20 years, 5% interest, all FAA growth happens | Optimistic, so three cases are shown and all values can be changed |
| Forecast | SFO only, up to 12 months | 80% range; 5.0% average error in the backtest |

Scope: the six New England states, Alaska and California, traffic for 2024 and 2025, delays for 2025.

### Passenger forecast

`scripts/forecast.py` forecasts SFO's monthly boarding passengers, the only airport here with a long monthly
history. It runs offline; the chat only reads the published result and never fits a model.

- Four models are compared: the same month last year (the baseline), last year adjusted for recent growth,
  the same with month length, weekends and Easter taken out, and STL with exponential smoothing.
- Each is tested on past months it had not seen. The published model had an average error of 5.0%, against 5.9%
  for the baseline.
- It forecasts passengers who flew, not demand. For years ahead, use the FAA forecast.
- A forecast belongs to one data snapshot. After an ingest that loads new data, run the script again.

### Query tables

`application/query.py` answers "which", "top" and "per month" questions with a table. Gemini only picks names from
a fixed list: a subject (traffic, routes or delays), one or two dimensions, up to four metrics, the order and the
number of rows. Python turns them into one SQL query; free-form SQL is never accepted, and values are always bound
as parameters. Each rate is shown next to the count behind it. A period must lie within one calendar year.

### Screening score (`screen-v1`)

Four indicators, 25% each, each scaled to 0–100 between fixed bounds:

| Indicator | 0 points at | 100 points at |
|---|---|---|
| Passenger growth on the previous year | 0% | 15% |
| Seats filled | 70% | 95% |
| FAA forecast growth per year, next 5 years | 0% | 6% |
| Departures delayed 15+ minutes | 10% | 35% |

- Airports need at least 10,000 departing passengers a year, the FAA's threshold for a primary airport.
- The delay rate is used only when delay records cover at least half of an airport's departures.
- An airport missing any indicator gets no score rather than a score with zeros. A separate two-indicator
  ranking (growth and seats filled, 50% each) covers every eligible airport.
- "Rank range" shows the best and worst rank when each indicator in turn gets double weight.
- These bounds and weights are engineering assumptions, not industry standards.

**Project size that fees could repay (`fee-v1`).** A separate scenario next to the score: the passengers the FAA
expects to be added, times an airport fee ($4.50, the legal maximum), over 20 years at 5% interest. All values can
be changed below the ranking or in chat ("use a $3 fee and 15 years"). It is not profit: construction cost and other
airport income are not public data. See the [scoring policy](docs/scoring-policy.md).

## Data

| Source | What it gives | Rows loaded | Period |
|---|---|---:|---|
| [BTS T-100 Segment](https://www.transtats.bts.gov/DL_SelectFields.aspx?QO_fu146_anzr=Nv4+Pn44vr45&gnoyr_VQ=FMG) | Monthly departures, seats, passengers and distance per route and airline | 222,625 | 2024–2025 |
| [BTS On-Time Performance](https://www.transtats.bts.gov/DL_SelectFields.aspx?QO_fu146_anzr=b0-gvzr&gnoyr_VQ=FGJ) | Every domestic flight of the larger US airlines: delays, cancellations, causes | 1,747,413 | 2025 |
| [FAA Terminal Area Forecast](https://taf.faa.gov/) | Official yearly passengers, history and forecast, by fiscal year | 22,207 | to 2055 |
| [DataSF passenger statistics](https://data.sf.gov/Transportation/Air-Traffic-Passenger-Statistics/rkru-6vcg) | SFO monthly passengers (REST API) | 304 | 2018–Aug 2026 |
| [NOAA Aviation Weather API](https://aviationweather.gov/data/api/) | Airport ICAO codes and coordinates (REST API) | – | current |
| [John Wayne Airport settlement](https://www.ocair.com/about/administration/settlement-agreement/key-provisions-settlement-agreement/) | SNA passenger caps, quoted by hand in `data/facts/verified_facts.json` | 4 facts | to 2030 |

- **In the page:** "Which data is loaded" at the top lists every source with its states, period and row count.
- **States loaded:** the six New England states (CT, MA, ME, NH, RI, VT), Alaska and California.
- **Raw files:** downloads are kept in `data/raw/` (about 360 MB, not in git), named by content hash. Running
  the ingest again reuses them and adds no rows.
- **Bad rows:** any are set aside in `raw.quarantine`, not dropped silently.
- **SFO runway capacity:** not loaded, because the official SFO page could not be read automatically.

Checked against independent measurements (`tests/integration/`):
- **Anchorage 2025:** 999 of 36,053 scheduled passenger departures were long-haul (2.77%). The share was
  48.13% for cargo and 31.03% for all services.
- **LAX vs SNA, January 2025:**

  | | LAX | SNA |
  |---|---|---|
  | Departures delayed | 13.85% | 15.82% |
  | Departures cancelled | 1.04% | 1.73% |

## Run it locally

### Everything in Docker

You need Git, Docker with Compose 2.24 or newer, and about 5 GB of free disk space. Local Python or Node is not
needed. Ports 5173, 5443, 8000 and 5440 must be free.

```bash
git clone https://github.com/morgalut/deloitte_task.git
cd deloitte_task
cp .env.example .env            # first time only
docker compose up --build -d
```

To type your own questions, put a Gemini key ([Google AI Studio](https://aistudio.google.com/apikey)) into `.env` as
`GEMINI_API_KEY=...` before the last command. Without one, the example questions still work.

Then open **http://localhost:5173**. API documentation is at **http://localhost:8000/docs**.

| Container | What it does | Address on this computer |
|---|---|---|
| `postgres` | Database | `127.0.0.1:5440` |
| `setup` | Prepares tables, data and forecast once, then exits | - |
| `backend` | API | `127.0.0.1:8000` |
| `frontend` | The built page, served by nginx, which passes `/api` to the backend | `127.0.0.1:5173`, and `5443` for phones (https) |

Only this computer can reach them, because the app has no user accounts. Without `.env` the example questions
still work. The containers use the development database passwords in `docker-compose.yml`; `.env` supplies only
the model and tracing settings. After changing `.env`, run `docker compose up -d` again.

Startup runs in this order:

1. `postgres` starts and passes its readiness check.
2. The one-off `setup` service applies migrations and creates the reader/query roles.
3. If no current snapshot exists, setup runs ingestion for **2025** (including 2024 comparison traffic).
   Downloads themselves check source availability and use the existing retry/validation logic. There is
   no separate website preflight that could prevent use of a valid cache.
4. Setup publishes the SFO passenger forecast if the snapshot has no published forecast for the current
   forecasting code (including the CLI's model choices and defaults). Otherwise, it reuses the existing forecast.
5. Setup exits. `backend` starts only if setup succeeded, and `frontend` once the backend is ready.

**The first start took 13 and 23 minutes in two tests**, almost all of it downloading about 360 MB from slow public
servers, so please wait for `setup` to finish. It needs internet access. An exited `setup` container with code
**0** is expected. On later starts, an existing snapshot and matching forecast avoid downloads and model
fitting. If the page does not open, look at setup first, then retry:

```bash
docker compose logs -f setup
docker compose ps -a
docker compose up -d
```

Watch the app with `docker compose logs -f backend`, and stop it with `docker compose down`.

Without a Gemini key, or while Gemini does not answer, the example questions still work because they run the
calculation directly. Other typed questions need a key.

Database rows and raw downloads are retained in separate named volumes, `pgdata` and `rawdata`.
`docker compose down` preserves both. **`docker compose down -v` deletes both.**
There is no scheduled data refresh. To explicitly update the data and prepare its forecast:

```bash
docker compose run --rm setup python -m scripts.setup --refresh
```

To reprocess cached files without forcing new downloads, replace `--refresh` with `--ingest`.
To change the traffic year, include `--ingest --year 2026` (only when all required months are available).
`--year` alone controls a missing-snapshot load; it does not replace an existing snapshot.
The setup lock serializes concurrent setup jobs. A failed required download preserves the previous
snapshot; NOAA metadata remains optional. Refreshing does not stop an already running API.

For a statistics-only installation, override the `setup` command in a Compose override file to
`["python", "-m", "scripts.setup", "--skip-forecast"]`. Forecast generation is required by the default
setup configuration, so a forecast publication failure otherwise causes setup to exit unsuccessfully.

### On a phone

The page adapts to phones and can be added to the home screen, where it opens full screen with its own icon.
To open it from a phone on the same Wi-Fi:

1. Add `FRONTEND_BIND=0.0.0.0` to `.env` and run `docker compose up -d`. **Anyone on that network can then use the
   app and your Gemini quota, because there is no login.** Remove the line and run it again to close the app.
2. On the phone, open `https://<address of this computer>:5443` (`hostname -I` shows the address, usually first).
3. The browser warns once that it does not know the certificate. That is expected: the app makes its own, because
   no public authority issues one for a home network. Choose "Advanced" and continue, only for this address.
4. Tap "Speak" and allow the microphone.
5. Optional: choose "Add to Home screen" in the browser menu (on an iPhone: Share, then "Add to Home Screen").

The `https` address is needed because browsers allow the microphone only there; `http://localhost:5173` on this
computer is an exception. With an unknown certificate, Android may add a shortcut instead of a full installation.
On an iPhone, use "Speak" in Safari itself if it does not work from the home screen.

### In the cloud

The live version runs this way. There is no login, so anyone with the link can use it.

[docs/deployment.md](docs/deployment.md) explains how to run the page on Firebase Hosting, the backend on Render and
the database on Supabase.

### Running the API and page outside Docker

For development. Ports 8000 and 5173 must be free: run `docker compose stop frontend backend` first. Needs Docker, [uv](https://docs.astral.sh/uv/) and Node 22.

```bash
cd deloitte_task                  # the folder of the repository
cp .env.example .env              # then add GEMINI_API_KEY (optional: the example questions work without it)
docker compose up -d --wait postgres # PostgreSQL only, on 127.0.0.1:5440
uv sync                           # Python 3.12 and packages
uv run alembic upgrade head       # create the tables and the accounts airport_reader and airport_query
uv run python -m scripts.ingest   # download and load the data: first run 10 to 25 minutes, later runs seconds
uv run python scripts/forecast.py # backtest the models and publish the SFO forecast
```

Run the last three commands again after updating the code.

Start the API and the chat page in two terminals:

```bash
uv run uvicorn airport_intel.main:app --host 127.0.0.1 --port 8000
```

```bash
cd frontend && npm ci && npm run dev    # open http://localhost:5173
```

API documentation with a "Try it out" button for every endpoint: http://127.0.0.1:8000/docs

### Settings (`.env`)

| Setting | Purpose |
|---|---|
| `GEMINI_API_KEY` | Gemini key. Leave empty to run without AI wording. |
| `GEMINI_MODEL` | Main model, default `gemini-3.5-flash-lite` |
| `GEMINI_FALLBACK_MODEL` | Tried when the main model fails or is slow, default `gemini-3.5-flash` |
| `GEMINI_CALL_SECONDS`, `GEMINI_FALLBACK_CALL_SECONDS`, `GEMINI_RUN_SECONDS` | Time limits: 4 s per main-model call, 8 s per fallback call, 28 s per question |
| `DATABASE_URL` | Owner account: migrations, ingest, runs and events |
| `DATABASE_READONLY_URL` | Read-only account `airport_reader` used by the calculations. For another password, run the migration with `AIRPORT_READER_PASSWORD=...` and use the same one here. |
| `DATABASE_QUERY_URL` | Account `airport_query` for query tables. For another password, run the migration with `AIRPORT_QUERY_PASSWORD=...` and use the same one here. |
| `DATABASE_TIMEOUT_SECONDS`, `QUERY_TIMEOUT_SECONDS` | Longest time for one database statement: 15 s, and 3 s for query tables. A small cloud database needs more. |
| `FRONTEND_ORIGIN` | Address of the page when it is not served together with the API, default `http://localhost:5173`. Several are separated by commas. |
| `LANGFUSE_PUBLIC_KEY`, `LANGFUSE_SECRET_KEY`, `LANGFUSE_BASE_URL` | Optional tracing. With both keys set, each question becomes one Langfuse trace holding its steps and model calls (prompt, reply, model, tokens, time, errors), grouped by conversation. |

If BTS is down, download the ZIP by hand from the BTS page and import it:

```bash
uv run python -m scripts.ingest --import-file BTS_T100 AK-2025 ~/Downloads/T100.zip
uv run python -m scripts.ingest
```

## Tests

```bash
uv run pytest                 # 495 tests: unit and real-data tests (needs PostgreSQL and the ingested data)
uv run pytest tests/unit      # unit tests only, no database needed
uv run ruff check src tests scripts migrations   # code style
```

Frontend:

```bash
cd frontend
npm run build                 # type check and build
npm run lint
npx playwright install chromium   # once
npm run test:e2e              # 32 browser tests; stop `npm run dev` first (Vite allows one dev server per project)
```

The browser tests answer every `/api` call from fixtures, so they need neither the API nor the database. To use
a Chromium you already have, set its path: `CHROMIUM_PATH=/path/to/chrome npm run test:e2e`.

| Test file | Checks |
|---|---|
| `tests/integration/test_snapshot.py` | Loaded data matches independent figures; a second ingest changes nothing |
| `tests/integration/test_long_haul_snapshot.py` | Anchorage long-haul figures at 2,500 / 3,000 / 3,500 miles |
| `tests/integration/test_step5_snapshot.py` | LAX vs SNA, New England ranking, SFO demand on real data |
| `tests/integration/test_api.py` | Every endpoint, errors, idempotency, live event replay |
| `tests/integration/test_run_owner.py` | A second server never fails runs of a live server; runs of a dead one are failed |
| `tests/integration/test_readonly_role.py` | `airport_reader` can read the data, cannot write anywhere or read conversations |
| `tests/unit/test_providers.py` | Download retries, blocked hosts, bad files, schema changes |
| `tests/unit/test_long_haul.py`, `test_statistics.py`, `test_scoring.py` | Formulas, boundaries such as 2,999 / 3,000 / 3,001 miles, missing values |
| `tests/unit/test_agent.py`, `test_grounding.py`, `test_agent_review_regressions.py` | Planning, follow-ups, model offline, invented numbers rejected, prompt injection |
| `tests/unit/test_llm_limits.py`, `test_llm_cancel.py`, `test_llm_tracing.py` | Time limits and fallback, cut-off of a server that never answers, Langfuse records and log lines |
| `tests/unit/test_backtest.py`, `test_forecast_*.py`, `test_stl_ets.py`, `tests/integration/test_forecast_publish.py` | Forecast models, backtest, publishing and the forecast answer |
| `tests/unit/test_query.py`, `tests/integration/test_query_views.py` | Query tables: allowed names only, SQL, wording, match with the other analyses, `airport_query` rights |
| `tests/integration/test_state_scope.py` | Data loaded for some states does not count as coverage for others |
| `tests/unit/test_run_recovery.py`, `tests/integration/test_session_order.py` | Saving answers after a database failure, order of follow-ups |
| `tests/unit/test_investment.py` | Project size from passenger fees: hand-checked sums, limits, missing years, score unchanged |
| `tests/unit/test_architecture.py` | Layers only import inwards |
| `frontend/e2e/chat.spec.ts` | Chat page with test fixtures: answers, threshold change, errors, reload, 360 px width |
| `frontend/e2e/mobile.spec.ts` | A conversation by touch on a phone, control sizes, installing as an app |
| `frontend/e2e/voice.spec.ts` | Speaking a question and reading an answer aloud, with simulated speech; a browser without it |
| `frontend/e2e/sections.spec.ts` | Extra result tables (limits, second ranking, unscored airports), the fee assumptions form, 360 px width |
| `frontend/e2e/forecast-format.spec.ts` | Number formatting in forecast answers |

## Test the API with curl

With the API running on port 8000. Requests need `python3` only to read ids from the JSON replies.

```bash
API=http://127.0.0.1:8000

# Health and loaded data
curl $API/health
curl $API/ready
curl $API/api/data/status
curl "$API/api/airports?search=anchorage"
curl "$API/api/airports?region=New%20England"

# Start a conversation
SID=$(curl -s -X POST $API/api/sessions | python3 -c 'import sys,json; print(json.load(sys.stdin)["session_id"])')

# Ask a question in plain English (uses Gemini)
RID=$(curl -s -X POST $API/api/sessions/$SID/runs -H 'Content-Type: application/json' \
  -d '{"message": "What is the percentage of long haul flights out of Anchorage airport?"}' \
  | python3 -c 'import sys,json; print(json.load(sys.stdin)["run_id"])')

# Watch the steps live (ends when the run finishes), then read the answer
curl -N $API/api/runs/$RID/events
curl $API/api/runs/$RID

# A follow-up in the same conversation keeps airport and year
curl -X POST $API/api/sessions/$SID/runs -H 'Content-Type: application/json' \
  -d '{"message": "what about 2500 miles?"}'

# The whole conversation
curl $API/api/sessions/$SID/messages
```

Run a calculation directly, without Gemini, with `tool_request`:

```bash
curl -X POST $API/api/sessions/$SID/runs -H 'Content-Type: application/json' \
  -d '{"message": "ANC long haul", "tool_request": {"tool": "long_haul", "args": {"airport": "ANC", "year": 2025, "threshold_miles": 3000}}}'

curl -X POST $API/api/sessions/$SID/runs -H 'Content-Type: application/json' \
  -d '{"message": "LAX vs SNA", "tool_request": {"tool": "compare", "args": {"airports": ["LAX", "SNA"], "year": 2025}}}'

curl -X POST $API/api/sessions/$SID/runs -H 'Content-Type: application/json' \
  -d '{"message": "New England", "tool_request": {"tool": "rank", "args": {"region": "New England", "year": 2025}}}'

curl -X POST $API/api/sessions/$SID/runs -H 'Content-Type: application/json' \
  -d '{"message": "SFO demand", "tool_request": {"tool": "demand", "args": {"airport": "SFO", "year": 2025}}}'

curl -X POST $API/api/sessions/$SID/runs -H 'Content-Type: application/json' \
  -d '{"message": "SFO forecast", "tool_request": {"tool": "forecast", "args": {"airport": "SFO", "horizon": 12}}}'

curl -X POST $API/api/sessions/$SID/runs -H 'Content-Type: application/json' \
  -d '{"message": "ANC top routes", "tool_request": {"tool": "query", "args": {"subject": "routes", "dimensions": ["destination"], "metrics": ["passengers"], "airports": ["ANC"], "limit": 5}}}'
```

Each call returns `{"run_id": ..., "state": "STARTED"}`. Read the result with `curl $API/api/runs/<run_id>`.

Errors are plain JSON:

```bash
curl $API/api/runs/00000000-0000-0000-0000-000000000000        # 404 unknown run
curl -X POST $API/api/sessions/$SID/runs -H 'Content-Type: application/json' -d '{"message": ""}'   # 422
```

## Look at the data

```bash
docker compose exec postgres psql -U airport
```

```sql
-- Anchorage long-haul share, scheduled passenger flights, 2025
SELECT sum(departures_performed) FILTER (WHERE distance_miles >= 3000) AS long_haul,
       sum(departures_performed) AS departures
FROM core.flight_segment_month
WHERE origin = 'ANC' AND class = 'F' AND seats > 0 AND month >= '2025-01-01';

-- What each snapshot contains
SELECT snapshot_id, created_at, is_current FROM analytics.snapshot;

-- Steps of the latest question
SELECT sequence, event_type, status, duration_ms
FROM observability.run_event
WHERE run_id = (SELECT run_id FROM agent.run ORDER BY started_at DESC LIMIT 1)
ORDER BY sequence;
```

| Schema | Tables |
|---|---|
| `raw` | `ingest_run` (one row per downloaded file, with hash), `quarantine` (rejected rows) |
| `core` | `flight_segment_month`, `flight_ontime`, `airport_passenger_month`, `airport_forecast_annual`, `airport` |
| `knowledge` | `fact` (hand-checked limits with quote and source) |
| `analytics` | `snapshot`, `snapshot_ingest`; views `airport_monthly`, `route_monthly`, `delay_monthly` |
| `forecast` | `run`, `point`, `backtest` |
| `agent` | `conversation`, `run`, `worker` |
| `observability` | `run_event` |

## Known limitations

- **No terminal capacity data**, so no airport can be confirmed as an expansion candidate.
- **Delay records** cover domestic flights of the larger US airlines only; every comparison shows how much of
  each airport they cover.
- **The data covers** the six New England states, Alaska and California. Other airports would need their
  states added to the ingest.
- **Gemini's models are often overloaded.** The app then switches to the fallback model, or answers with the
  calculated text only.
- **The explanation checker uses word rules.** It can miss a comparison that names no airport, such as "the
  passenger share is higher than the cargo share".
- **The DNS lookup** before a model call has no time limit.
- **Forecasts exist for SFO only**, because no other airport here has a long monthly history.
