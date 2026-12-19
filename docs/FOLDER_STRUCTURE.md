# Folder structure for existing code

## Airport Investment Intelligence Agent

This document applies the repository-tree format from the supplied build specification to the existing project. Paths and filenames reflect the current implementation. It is a documentation reference; it does not require code changes, file moves, renaming, or implementation of the specification's proposed features.

### Repository structure

Python package marker files (`__init__.py`), generated files, installed dependencies, and private environment files are omitted for readability. Comments describe the existing responsibilities.

```text
airport-intelligence/
├── pyproject.toml                         # Python dependencies, packaging, pytest and Ruff settings
├── uv.lock                                # Locked Python dependencies
├── docker-compose.yml                     # Database, one-off setup, backend and frontend
├── render.yaml                            # Backend service on Render
├── Dockerfile                             # Python image for setup and the backend API
├── .dockerignore                          # Excludes local secrets, caches and generated build files
├── .env.example                           # Example settings for the locally running application
├── .gitignore
├── README.md                              # Setup, usage, API examples and verification instructions
├── alembic.ini                            # Alembic configuration
│
├── docs/
│   ├── FOLDER_STRUCTURE.md                # This existing-code folder map
│   ├── architecture.md                   # Architecture and implementation boundaries
│   ├── api-contract.md                   # API request/response contracts
│   ├── deployment.md                      # Running in the cloud: Firebase, Render, Supabase
│   ├── scoring-policy.md                 # Existing screening policy and assumptions
│   └── feasibility-and-limitations.md    # Evidence gaps and limits of investment conclusions
│
├── migrations/                            # Existing Alembic directory
│   ├── env.py                            # Migration environment and database connection
│   ├── script.py.mako                    # Migration template
│   └── versions/
│       ├── 0001_initial.py               # Initial schemas and tables
│       ├── 0002_flight_lookup_indexes.py # Flight lookup indexes
│       ├── 0003_run_owner.py             # Run ownership and heartbeat tracking
│       ├── 0004_readonly_role.py         # Analytics reader role
│       ├── 0005_forecast_tables.py       # Forecast runs, points and backtest storage
│       ├── 0006_session_request_order.py # Conversation request ordering
│       └── 0007_query_views.py           # Approved query views and restricted query role
│
├── data/
│   ├── facts/
│   │   └── verified_facts.json           # Curated facts with sources and validity information
│   └── raw/                              # Gitignored raw-download cache and metadata
│
├── scripts/
│   ├── setup.py                          # Migrate; load missing data; prepare missing forecast
│   ├── ingest.py                         # Download/import data and publish a snapshot
│   └── forecast.py                       # Backtest models and publish the SFO forecast
│
├── src/airport_intel/
│   ├── main.py                           # FastAPI application, lifespan and router registration
│   ├── bootstrap.py                      # Service wiring, workers and request execution
│   ├── config.py                         # Environment settings and project paths
│   │
│   ├── domain/                           # Domain contracts and deterministic metric/scoring rules
│   │   ├── airport.py                    # Airport model, states and regions
│   │   ├── answer.py                     # Answers, tool results, tables, charts and sections
│   │   ├── contracts.py                  # Shared contracts, metrics, facts and evidence types
│   │   ├── errors.py                     # Typed analysis errors
│   │   ├── metrics.py                    # Metric calculations and population definitions
│   │   ├── investment.py                 # Project size that extra passenger fees could repay
│   │   └── scoring.py                    # Screening policy, normalization and weights
│   │
│   ├── application/                      # Deterministic analysis use cases and ports
│   │   ├── ports.py                      # Analytics repository and LLM interfaces
│   │   ├── results.py                    # Shared result, metric and evidence construction
│   │   ├── periods.py                    # Period handling and deterministic formatting
│   │   ├── long_haul.py                  # Long-haul departure shares and threshold sensitivity
│   │   ├── compare_airports.py           # Airport comparison calculations
│   │   ├── rank_airports.py              # Regional screening and ranking sensitivity
│   │   ├── demand_analysis.py            # Service shortfall, traffic and delay-cause analysis
│   │   ├── forecast_view.py              # Formats stored passenger forecasts for answers
│   │   ├── query.py                      # Structured query contracts, validation and results
│   │   ├── analytics/
│   │   │   └── statistics.py             # Shared statistical calculations
│   │   └── forecasting/                  # Offline forecasting and model evaluation
│   │       ├── types.py                  # Series, fitted models and forecast points
│   │       ├── calendar.py               # Calendar features
│   │       ├── profile.py                # Series profiling and anomaly indicators
│   │       ├── backtest.py               # Rolling/expanding backtest evaluation
│   │       ├── metrics.py                # Forecast accuracy metrics
│   │       ├── champion.py               # Deterministic champion-selection policy
│   │       ├── publish.py                # Builds the forecast bundle and empirical intervals
│   │       └── models/
│   │           ├── seasonal_naive.py     # SN seasonal baseline
│   │           ├── seasonal_drift.py     # Seasonal drift models
│   │           ├── rcsn.py               # Calendar-adjusted seasonal model
│   │           ├── stl_ets.py            # STL decomposition and damped ETS
│   │           └── median.py             # Median ensemble implementation
│   │
│   ├── infrastructure/                   # External services, persistence and provider adapters
│   │   ├── database/
│   │   │   ├── postgres_repository.py    # Snapshot-scoped analytics reads
│   │   │   ├── query_compiler.py         # Parameterized SQL over approved views
│   │   │   ├── ingest.py                 # Validated loading and transactional snapshot publication
│   │   │   └── forecast_store.py         # Forecast publication and storage
│   │   ├── providers/
│   │   │   ├── http.py                   # Bounded HTTP requests, retries, raw cache and ZIP handling
│   │   │   ├── bts.py                    # BTS T-100 and On-Time downloads/parsers
│   │   │   ├── faa.py                    # FAA Terminal Area Forecast download/parser
│   │   │   ├── socrata.py                # DataSF monthly SFO passenger data
│   │   │   └── noaa.py                   # Optional airport metadata enrichment
│   │   ├── events/
│   │   │   └── run_store.py              # Sessions, runs, events, ordering and recovery
│   │   ├── llm/
│   │   │   ├── gemini.py                 # Gemini provider and request transport
│   │   │   └── traced.py                 # Model-call tracing adapter
│   │   └── observability/
│   │       └── langfuse_run.py           # Optional per-question Langfuse traces
│   │
│   ├── agent/                            # Typed planning and answer workflow
│   │   ├── plan.py                       # Intent, period, airport resolution and planner validation
│   │   ├── state.py                      # Graph state and run context
│   │   ├── tools.py                      # Maps checked plans to deterministic analyses
│   │   ├── llm.py                        # Model-call budgets, retries and fallback orchestration
│   │   ├── prompts.py                    # Planning and explanation prompts
│   │   ├── grounding.py                  # Deterministic checks for unsupported explanation claims
│   │   └── graph.py                      # Resolve → plan → scope → calculate → compose/check
│   │
│   └── presentation/
│       └── api/                          # HTTP request/response boundary
│           ├── deps.py                   # Request schemas, service dependencies and direct plans
│           ├── errors.py                 # HTTP exception handling
│           ├── health.py                 # Process health endpoint
│           ├── ready.py                  # Database and snapshot readiness endpoint
│           ├── data_status.py            # Snapshot coverage and model-configuration status
│           ├── airports.py               # Airport lookup endpoint
│           ├── create_session.py         # Conversation creation endpoint
│           ├── start_run.py              # Question/direct-analysis submission endpoint
│           ├── get_run.py                # Run state and answer endpoint
│           ├── run_events.py             # SSE event stream and replay
│           └── session_messages.py       # Persisted conversation history endpoint
│
├── frontend/                             # Existing React + TypeScript + Vite UI; runs locally
│   ├── package.json                      # Dependencies and build/lint/test commands
│   ├── package-lock.json
│   ├── index.html
│   ├── vite.config.ts                    # Development API proxy and build configuration
│   ├── tsconfig.json
│   ├── tsconfig.app.json
│   ├── tsconfig.node.json
│   ├── playwright.config.ts              # Browser-test configuration
│   ├── Dockerfile                        # Builds the page and serves it with nginx
│   ├── nginx.conf                        # Page files, and /api passed to the backend
│   ├── firebase.json                     # Page on Firebase Hosting
│   ├── certificate.sh                    # Makes the https certificate when the container starts
│   ├── .dockerignore                     # Files kept out of the image
│   ├── .oxlintrc.json                     # Frontend lint configuration
│   ├── .gitignore
│   ├── public/
│   │   ├── font-licenses.txt             # Licences of the fonts
│   │   ├── manifest.json                 # Name and icons of the installed app
│   │   ├── *.png                         # Home-screen icons
│   │   └── favicon.svg
│   ├── src/
│   │   ├── main.tsx                      # React entry point
│   │   ├── App.tsx                       # Chat page and conversation state
│   │   ├── api.ts                        # Backend HTTP client and event subscription
│   │   ├── types.ts                      # Frontend request/result contracts
│   │   ├── format.ts                     # Display formatting
│   │   ├── coverage.ts                   # Coverage presentation helpers
│   │   ├── questions.ts                  # Example questions
│   │   ├── session.ts                    # Local session identifier handling
│   │   ├── speech.ts                     # Voice input and reading aloud, in the browser
│   │   ├── steps.ts                      # Progress-step presentation
│   │   ├── useRunEvents.ts               # Run-event subscription hook
│   │   ├── index.css                     # Light and dark theme, layout and responsive styles
│   │   ├── fonts/                        # Open-licence fonts, served with the page
│   │   └── components/
│   │       ├── Composer.tsx              # Question input
│   │       ├── EmptyState.tsx            # Initial chat view
│   │       ├── ExampleList.tsx           # Example question controls
│   │       ├── RunView.tsx               # Run lifecycle and answer display
│   │       ├── AnswerView.tsx            # Answer text, metrics and evidence
│   │       ├── Chart.tsx                 # ECharts visualizations
│   │       ├── DataCoverage.tsx          # Data coverage details
│   │       ├── DataTable.tsx             # Result tables
│   │       ├── SectionList.tsx           # Structured analytical sections
│   │       ├── StepList.tsx              # Execution progress
│   │       ├── InvestmentForm.tsx        # Assumptions for the fee-funded project size
│   │       └── ThresholdForm.tsx         # Long-haul threshold controls
│   └── e2e/
│       ├── fixtures.ts                   # Browser-test fixtures
│       ├── chat.spec.ts                  # Chat behavior tests
│       ├── sections.spec.ts              # Analytical-section rendering tests
│       ├── voice.spec.ts                 # Voice tests with simulated speech
│       ├── mobile.spec.ts                # Phone layout, touch and installation
│       └── forecast-format.spec.ts       # Forecast formatting tests
│
└── tests/
    ├── conftest.py                       # Shared pytest fixtures and configuration
    ├── unit/
    │   ├── test_agent.py
    │   ├── test_agent_review_regressions.py
    │   ├── test_architecture.py
    │   ├── test_backtest.py
    │   ├── test_contracts.py
    │   ├── test_forecast_code_version.py
    │   ├── test_forecast_metrics.py
    │   ├── test_forecast_models.py
    │   ├── test_forecast_state.py
    │   ├── test_forecast_view.py
    │   ├── test_grounding.py
    │   ├── test_investment.py
    │   ├── test_langfuse_run_trace.py
    │   ├── test_llm_cancel.py
    │   ├── test_llm_limits.py
    │   ├── test_llm_tracing.py
    │   ├── test_long_haul.py
    │   ├── test_providers.py
    │   ├── test_query.py
    │   ├── test_rank_coverage.py
    │   ├── test_region_coverage.py
    │   ├── test_run_recovery.py
    │   ├── test_scoring.py
    │   ├── test_setup.py
    │   ├── test_statistics.py
    │   └── test_stl_ets.py
    └── integration/
        ├── test_api.py
        ├── test_forecast_publish.py
        ├── test_health.py
        ├── test_long_haul_snapshot.py
        ├── test_query_views.py
        ├── test_readonly_role.py
        ├── test_run_owner.py
        ├── test_session_order.py
        ├── test_snapshot.py
        ├── test_state_scope.py
        └── test_step5_snapshot.py
```

### Mapping the supplied layout to the existing project

| Supplied specification location | Existing project location |
|---|---|
| `airport-investment-agent/` | `airport-intelligence/` |
| `alembic/versions/` | `migrations/versions/` |
| `data/cache/` | `data/raw/` |
| `docs/DESIGN.md` | Existing documentation is split across `docs/architecture.md`, `docs/scoring-policy.md`, `docs/feasibility-and-limitations.md`, and `docs/api-contract.md`. |
| `domain/models.py` | Contracts are split across `domain/airport.py`, `domain/answer.py`, and `domain/contracts.py`; errors are in `domain/errors.py`. |
| `domain/query_spec.py` and `application/query_service.py` | Structured query contracts and service logic are in `application/query.py`. |
| `domain/forecasting.py` | Champion-selection logic is in `application/forecasting/champion.py`; training and evaluation occupy the rest of `application/forecasting/`. |
| `domain/grounding.py` | `agent/grounding.py` |
| `infrastructure/ingestion/` | Provider adapters are in `infrastructure/providers/`; database loading is in `infrastructure/database/ingest.py`. |
| `infrastructure/query_compiler.py` | `infrastructure/database/query_compiler.py` |
| `application/analysis_service.py` | Existing analyses each have their own module in `application/`. |
| `application/session_store.py` | Persistent conversation/run storage is in `infrastructure/events/run_store.py`; graph state is in `agent/state.py`. |
| `application/tools.py` | `agent/tools.py` |
| `agent/llm_client.py` | Budget/fallback orchestration is in `agent/llm.py`; the provider adapter is in `infrastructure/llm/gemini.py`. |
| `agent/orchestrator.py` | `agent/graph.py` |
| `api/main.py` and `api/routes.py` | `main.py` and individual route modules under `presentation/api/` |
| `ui/` | `frontend/` |
| `tests/benchmarks/` | Existing benchmark-related coverage is distributed across `tests/unit/`, `tests/integration/`, and `frontend/e2e/`. |

These mappings identify where existing responsibilities live. They do not assert that all capabilities in the supplied specification are implemented or equivalent. No new schema, endpoint, scoring formula, threshold, provider, or dependency is introduced by this document.
