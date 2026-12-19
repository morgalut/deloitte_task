# API contract

JSON shapes are defined in `src/airport_intel/domain/answer.py`. Decimals are sent as strings.

| Endpoint | Request | Response |
|---|---|---|
| `POST /api/sessions` | - | 201 `{session_id}` |
| `POST /api/sessions/{id}/runs` | `{message, idempotency_key?, tool_request?}` | 202 `{run_id, state}` |
| `GET /api/runs/{id}` | - | `{run_id, session_id, question, state, answer: Answer \| null, started_at, finished_at}` |
| `GET /api/runs/{id}/events` | `Last-Event-ID` header | `text/event-stream` |
| `GET /api/sessions/{id}/messages` | - | `{messages: [run, ...]}` oldest first, same shape as `GET /api/runs/{id}` |
| `GET /api/airports` | `?search=&region=` | `{airports: [{airport_id, code, name, city, state}]}` |
| `GET /api/data/status` | - | `{snapshot_id, created_at, coverage, model_available}`; `snapshot_id` null if nothing is loaded |

`tool_request` runs a tool directly, without the model. It is used by the example chips when no model is
available and by the threshold control:
`{"tool": "long_haul", "args": {"airport": "ANC", "year": 2025, "threshold_miles": 3000}}`.
Other tools: `compare` `{"airports": ["LAX", "SNA"], "year": 2025}`, `rank`
`{"region": "New England", "year": 2025}`, `demand` `{"airport": "SFO", "year": 2025}`,
`forecast` `{"airport": "SFO", "horizon": 12}`.
`query` `{"subject": "routes", "dimensions": ["destination"], "metrics": ["passengers"], "airports": ["ANC"],
"year": 2025, "limit": 5}`.
`rank` takes a region ("New England"), a loaded state by name or code, or "all loaded states", and optional
`investment` `{"fee_usd": 4.5, "years": 20, "interest_percent": 5, "growth_percent": 100}` (these are the
defaults; limits: up to 4.5, 5-30, 0-15, 10-150). A value outside the limits gives a `clarification` answer. The
assumptions used are in `scope.parameters`, the amounts in the section "Project size that extra passenger fees
could repay", in US dollars. They never change the score.
`threshold_miles` is 1-12000. `horizon` is 1-12 months (default 12).

`query` builds a table from fixed names, never from SQL:

| Field | Values |
|---|---|
| `subject` | `traffic`, `routes`, `delays` |
| `dimensions` (1-2) | `airport`, `state`, `month`; with `routes` also `destination`, `destination_country` |
| `metrics` (1-4) | `traffic`, `routes`: `passengers`, `seats`, `departures`, `seat_occupancy`. `delays`: `flights`, `eligible_flights`, `cancellation_rate`, `delay_rate`, `average_delay` |
| `airports` or `region` | up to 6 codes, or a region or state; not both. Neither means every loaded airport |
| `year`, `start_month`, `end_month` | default 2025, 1, 12 |
| `sort_by`, `descending` | a chosen metric or `month`; default the first metric, highest first, or oldest month first |
| `limit` | 1-50; default 10, or every month when the only dimension is `month` |
| `service` | `traffic`, `routes` only: `scheduled_pax` (default), `scheduled_cargo`, `pax_and_charter`, `all_reported` |
| `movement` | `delays` only: `departure` (default), `arrival` |

An unknown name is a 422. Known names that do not fit together give a `clarification` answer that says why.

`forecast` reads the newest published forecast of the current snapshot from `forecast.run/point/backtest`; it
never fits a model. Forecasts are published offline by `uv run python scripts/forecast.py` (backtest, champion
choice, refit). The result (`tool: "forecast"`) has a table of the last 24 actual months followed by the
forecast months (`actual`, `forecast` = champion, `lower`/`upper` = 80% range when calibrated, `baseline` =
seasonal naive), a line chart of `actual` and `forecast`, metrics with `state: "forecast"` for forecast values
and `"estimated"` for backtest errors, and sections "Backtest comparison of every model" and "How the champion
was chosen". Without a published forecast the result has `status: "insufficient_data"` and says to run the
script. `message` is 1-2000 characters and is always required (shown in the history).

Run `state`: `STARTED`, `RUNNING`, then one of `COMPLETED`, `PARTIAL`, `FAILED`.
A question that cannot be answered is a `COMPLETED` or `PARTIAL` run with an explanatory answer, not an HTTP error.

Errors: 422 invalid input, 404 unknown id, 409 idempotency key reused with a different message,
503 database unavailable. Body: `{detail}`.

SSE: `id:` is the sequence number, `event:` is always `run_event`, and `data:` is
`{event_id, run_id, sequence, event_type, stage, status, ts, duration_ms, payload}`.
Stored events are replayed after `Last-Event-ID`. The stream ends after `request.completed` or `request.failed`.
Clients drop duplicates by `event_id`. A comment line is sent as a heartbeat every 15 s.

Event types: `request.started`, `context.resolved`, `plan.created`, `llm.started`, `llm.completed`, `llm.failed`,
`tool.started`, `tool.completed`, `tool.failed`, `answer.validated`, `request.completed`, `request.failed`.
`llm.*` payloads carry `model`, `input_tokens`, `output_tokens` (null when unknown, never 0).
