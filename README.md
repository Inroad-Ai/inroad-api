# Inroad API

Inroad's FastAPI backend and its arq worker: users and auth, profile and
resume, personalized matching and ranking, saved companies, people, notes,
outreach through the user's Gmail, Apollo/Hunter enrichment with the user's
own keys, and the only API the web frontend calls.

## Where this fits

Repos under the `Inroad-Ai` GitHub org:

- `inroad-api` (this repo) — FastAPI backend plus arq worker, port 8000
- `inroad-web` — Next.js frontend; talks only to this API
- `inroad-sourcing` — FastAPI service plus arq worker, port 8001: public
  company data (discovery, crawling, Olostep, LLM extraction with evidence,
  ATS boards, public people, news and signals). Holds no user data; called
  only by this repo, with a service token
- `inroad-intelligence` — FastAPI service plus arq worker, port 8002:
  matching for opportunity alerts. Called only by this repo
- `inroad-docs` — architecture docs, rules, local full-stack setup

The current-state architecture, with diagrams, is `inroad-docs`'s
`docs/architecture/system-architecture.md`; flags, data flow and open gaps
are in `docs/architecture/sourcing-migration.md`.

## How research and matching work today

- **Research** (`POST /api/companies/research/stream?domain=`): with
  `INROAD_RESEARCH_ORCHESTRATION=job` (default) the route enqueues
  `complete_company_research` on this repo's arq queue and streams a replay
  of the job's per-user progress log from Redis. The response carries
  `X-Inroad-Research-Resumable: 1`, so a browser whose connection dropped
  (or that hit an API restart) re-opens the stream and gets the log from
  the start. `GET /api/companies/research/status?domain=` returns the
  user's latest state. With `INROAD_RESEARCH_BACKEND=sourcing` (default) the
  worker asks `inroad-sourcing` (`POST /v1/company-research` with
  `max_age_seconds=INROAD_RESEARCH_MAX_AGE_SECONDS`, so a recent run for the
  domain is shared), reads its dossier v2, runs the people and signals
  collections, applies the user's own Apollo/Hunter overlay, and saves the
  company for that user.
- **Matching** (`POST /api/companies/match`, then
  `GET /api/companies/match/{run_id}`): the worker runs the match graph.
  With `INROAD_MATCH_DISCOVERY_BACKEND=sourcing` (default) candidates come
  from `inroad-sourcing`'s `/v1/company-discovery` (at most 4 roles, 6
  generic skill terms, a city and a remote flag leave this service); the
  user's saved companies are dropped and the rest ranked here
  (`services/match_discovery.py`), then the top ones researched as above.
- `legacy` on either backend flag selects the old in-API Olostep/LLM path
  described in "Original prototype" below. Neither backend falls back to
  the other.

**The API worker is required for both research and matching.** See
"Running locally".

### Sourcing and service-token settings

| Variable | Default | Controls |
| --- | --- | --- |
| `INROAD_RESEARCH_BACKEND` | `sourcing` | `legacy` = old in-API research |
| `INROAD_MATCH_DISCOVERY_BACKEND` | `sourcing` | `legacy` = old in-API Olostep + LLM discovery |
| `INROAD_RESEARCH_ORCHESTRATION` | `job` | `job` = research runs in the API worker; `inline` = old in-process task |
| `INROAD_RESEARCH_MAX_AGE_SECONDS` | `86400` | Reuse window for shared research; a forced refresh asks for new |
| `INROAD_SOURCING_BASE_URL` | empty | Sourcing base URL; empty = sourcing not configured |
| `INROAD_SOURCING_CONNECT_TIMEOUT_SECONDS`, `INROAD_SOURCING_READ_TIMEOUT_SECONDS`, `INROAD_SOURCING_MAX_ATTEMPTS` | `3.0`, `10.0`, `3` | Per-call limits of `services/sourcing_client.py` |
| `INROAD_SOURCING_RESEARCH_TIMEOUT_SECONDS`, `INROAD_SOURCING_DISCOVERY_TIMEOUT_SECONDS` | `420`, `180` | How long the worker waits for a sourcing run (they also size the worker's `job_timeout`) |
| `INROAD_SERVICE_TOKEN_ISSUER` | `inroad-api` | Issuer of the Ed25519 service token |
| `INROAD_SERVICE_TOKEN_KEY_ID`, `INROAD_SERVICE_TOKEN_PRIVATE_KEY` | empty | Signing key; unset = service calls unavailable |
| `INROAD_SERVICE_TOKEN_LIFETIME_SECONDS` | `120` | Token lifetime (60 to 900) |
| `INROAD_ARQ_QUEUE_NAME` | `arq:queue` | This service's arq queue (sourcing uses its own) |

Generate a keypair with `uv run python scripts/generate_service_keypair.py`:
the private key goes into `INROAD_SERVICE_TOKEN_PRIVATE_KEY`, the public key
into `inroad-sourcing`'s `SERVICE_AUTH_TRUSTED_ISSUERS`. The key is
independent of `JWT_SECRET` and never derived from it.

## Original prototype (now the legacy research path)

> The sections from here to "Endpoints" describe the original in-memory
> research prototype this repo started as. Its orchestrator is what
> `INROAD_RESEARCH_BACKEND=legacy` still runs. The `GET /api/research?domain=`
> route it describes no longer exists (only `GET /api/research/history`
> does, filled only by the legacy path), and the bundled
> `app/static/index.html` still calls the removed route.

Concurrent, timeout-safe company research tool. Given a domain, it fetches
homepage content, recent news, and hiring signals in parallel and returns
a structured dossier, in the time of the slowest single call instead of
the sum of all three.

Measured against `stripe.com` on a home connection:

```
  homepage    1093 ms
  news         296 ms
  hiring      1455 ms
  SUM         2843 ms   <- what sequential code would cost
  CONCURRENT   765 ms   <- what run_research() actually costs
```

## Why this exists

Built as the capstone for "Modern Python and Async for AI Systems"; the core
lesson is the same mechanism every agent framework uses when it fans out
multiple tool calls in a single turn: run them concurrently, cap each with
its own timeout, and degrade gracefully when one fails instead of taking
down the whole response.

## Architecture

```mermaid
flowchart TB
    UI["app/static/index.html<br/><i>vanilla JS, no build step</i>"]
    API["app/main.py<br/><i>FastAPI routes only</i>"]
    ORCH["app/services/research.py<br/><b>run_research()</b><br/><i>TaskGroup + per-tool timeout</i>"]

    HP["homepage.py<br/>fetch_homepage()"]
    NW["news.py<br/>fetch_news()"]
    HR["hiring.py<br/>check_hiring()"]

    CLIENT["utils/http_client.py<br/><i>one shared AsyncClient</i>"]
    MODELS["models/dossier.py<br/><i>every field Optional</i>"]

    CACHE["services/cache.py<br/><b>TTLCache</b><br/><i>in-process, keyed by domain</i>"]
    HIST["services/history.py<br/><b>RunHistory</b><br/><i>in-process, newest first</i>"]

    SITE(["company homepage"])
    RSS(["Google News RSS"])
    ATS(["Greenhouse / Lever / careers page"])

    UI -->|"GET /api/research?domain="| API
    API -->|"GET /api/research/history"| HIST
    API --> ORCH
    ORCH <-->|"hit? return, skip fan-out"| CACHE
    ORCH -.->|"budget 1"| HP
    ORCH -.->|"budget 2"| NW
    ORCH -.->|"budget 3"| HR
    HP --> CLIENT
    NW --> CLIENT
    HR --> CLIENT
    CLIENT --> SITE
    CLIENT --> RSS
    CLIENT --> ATS
    ORCH -->|"on real fetch only"| HIST
    ORCH ==>|"CompanyDossier"| MODELS
    MODELS ==> API

    classDef orch fill:#1e5fd6,stroke:#1e5fd6,color:#fff
    classDef tool fill:#eef3ff,stroke:#1e5fd6,color:#14161a
    classDef ext fill:#f3f4f6,stroke:#9aa3b2,color:#14161a,stroke-dasharray:4 3
    classDef store fill:#fff4e0,stroke:#d98a1e,color:#14161a
    class ORCH orch
    class HP,NW,HR tool
    class SITE,RSS,ATS ext
    class CACHE,HIST store
```

Dotted arrows are the fan-out: three tasks started together, each wrapped in
its own `asyncio.timeout()`. The cache sits in front of all of it — a hit
returns before any task is created, so a repeat lookup costs no HTTP at all.

## Request flow

```mermaid
sequenceDiagram
    autonumber
    participant B as Browser
    participant A as FastAPI
    participant R as run_research()
    participant H as fetch_homepage
    participant N as fetch_news
    participant J as check_hiring

    B->>A: GET /api/research?domain=stripe.com
    A->>A: normalize_domain() + validate
    A->>R: run_research("stripe.com")

    Note over R: async with asyncio.TaskGroup()

    par all three start at t=0
        R->>H: budget 5s
        H-->>R: HomepageResult (1093ms)
    and
        R->>N: budget 5s
        N-->>R: NewsResult (296ms)
    and
        R->>J: budget 5s
        J--xR: ConnectError (site down)
        Note over R: caught, recorded as<br/>errors["hiring"], NOT re-raised
    end

    Note over R: TaskGroup exits once all three settle

    R-->>A: CompanyDossier(hiring=None, partial=True)
    A-->>B: 200 OK
    Note over B: two cards render,<br/>third shows "unavailable"
```

Step 12 is the whole design. If `check_hiring`'s exception were allowed to
escape its wrapper, `TaskGroup` would cancel the two siblings that had
already succeeded and the user would get nothing instead of two thirds.

## What's actually happening under the hood

- All three lookups run inside an `asyncio.TaskGroup`, not sequentially
- Each call has its own `asyncio.timeout()`, default 5s, so a dead site
  can't hang the other two
- A failed or timed-out call becomes `null` in the response, it never
  raises past the orchestrator
- One shared `httpx.AsyncClient` handles all outbound requests
- Repeat lookups inside `CACHE_TTL_SECONDS` skip the fan-out entirely and
  come back with `from_cache: true`

Details that are easy to get wrong:

- **The catch-all in `_run_tool` is load-bearing, not lazy.** `TaskGroup`
  cancels every sibling the moment one child raises. Swallowing per tool is
  what converts "one tool broke" into a partial dossier instead of no
  dossier. `asyncio.CancelledError` is deliberately re-raised so real
  teardown still works.
- **There are two timeout layers.** `asyncio.timeout()` can only fire at an
  `await` point, so a tool that blocks the event loop without yielding would
  sail past its own budget. `TOTAL_TIMEOUT` wraps the entire `TaskGroup` as a
  backstop.
- **`open_roles: null` and `open_roles: 0` mean different things.** `null` is
  "we found a careers page but never counted roles", `0` is "we counted and
  there are none".
- **A cache hit returns a copy, not the stored object.** `from_cache` is set
  via `model_copy`, because the cached dossier is shared with every future hit
  and with the history log — flipping the flag in place would corrupt both.
- **Cache hits are not history entries.** History records real fetches only,
  so three requests for the same domain in an hour show up as one run, not
  three.
- **Partial dossiers get cached too.** Retrying a dead site on every request
  for an hour is worse than briefly serving a "homepage unavailable"; the
  `errors` map says exactly what was missing. Lower `CACHE_TTL_SECONDS` if
  that trade-off doesn't suit you.

A partial dossier is still a `200`. `partial: true` and the `errors` map tell
the caller what's missing:

```json
{
  "domain": "example-that-is-down.com",
  "homepage": null,
  "news": { "query": "...", "count": 6, "items": [] },
  "hiring": { "is_hiring": true, "open_roles": 548, "source": "greenhouse" },
  "errors": { "homepage": "could not connect" },
  "partial": true,
  "from_cache": false,
  "elapsed_ms": 1279
}
```

Only malformed input is a `4xx` — `?domain=not a domain` returns `422`.

### Endpoints

| Route | Returns |
| --- | --- |
| `GET /` | The bundled single-page UI |
| `GET /api/research?domain=` | One `CompanyDossier` |
| `GET /api/research/history` | List of recent `CompanyDossier`, newest first |
| `GET /health` | Status plus the active timeout config |
| `GET /docs` | Interactive OpenAPI docs |

Measured against a running server, cold then warm:

```
GET /api/research?domain=stripe.com   from_cache false   1615 ms
GET /api/research?domain=stripe.com   from_cache true       0 ms
```

Domains are normalized before the cache is consulted, so
`?domain=https://www.Stripe.com/pricing` hits the same entry as
`?domain=stripe.com`.

CORS is enabled for `ALLOWED_ORIGIN` (default `http://localhost:3000`) so a
separately-hosted frontend can call the API. The bundled UI is same-origin and
doesn't need it.

## Running locally

> **This section predates Postgres, auth, the LLM pipeline, and the
> background job queue** and describes an earlier, in-memory version of this
> API. It's kept as-is rather than silently rewritten; treat the rest of
> this README with that in mind. The one thing that *is* current, because
> it's the thing that bites people, is below.

This app needs a running Postgres and Redis; it will not start without
them. If you only cloned this repo (a single backend ticket, say), clone
[`inroad-docs`](https://github.com/Inroad-Ai/inroad-docs) as a sibling and
run `docker compose up -d` there first, or point `DATABASE_URL`/`REDIS_URL`
at instances you already have running. See `inroad-docs`'s README for the
Quickstart; `inroad-docs/local/inroad-local.sh up` runs the whole stack
(this API and its worker, `inroad-sourcing`'s API and worker, and the web)
against loopback Postgres and Redis. Research on the default sourcing
backend needs `inroad-sourcing` running and `INROAD_SOURCING_BASE_URL` plus
the service-token key set.

Requires **Python 3.11 or newer**. `asyncio.TaskGroup` and `asyncio.timeout`
were both added in 3.11, and they are the two primitives the entire project is
built on. macOS system Python (3.9) will not work.

```bash
cd inroad-api
uv sync                            # creates .venv and installs from uv.lock

cp .env.example .env               # fill in DATABASE_URL, JWT_SECRET, FERNET_KEY at minimum
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --port 8000
```

### The arq worker is a second process - it's easy to forget it

Company matching ("Job Run") doesn't run inline: `POST /api/companies/match`
creates a `pipeline_runs` row, drops a job on Redis, and returns immediately.
Company research works the same way by default
(`INROAD_RESEARCH_ORCHESTRATION=job`): the stream route enqueues
`complete_company_research` and only replays its progress. A **separate
process**, the arq worker (`match_companies` and
`complete_company_research`), is what actually watches that queue and does
the work. Without it, the job just sits in Redis forever - not stuck, not
slow, never started - and the frontend waits on a run that structurally
cannot ever complete.

```bash
# needs Postgres + Redis running: docker compose up -d postgres redis (from the repo root)
source .venv/bin/activate
arq app.jobs.worker.WorkerSettings
```

Or run everything - Postgres, Redis, uvicorn, and the worker - with one
command:

```bash
./scripts/dev.sh
```

(`scripts/dev.sh` does not start `inroad-sourcing`; use
`inroad-docs/local/inroad-local.sh` for the full stack.)

For the admin panel, keep `INROAD_ADMIN_ENABLED=false` in `.env` and start
the feature-gated admin API plus its dedicated worker together:

```bash
./scripts/admin-dev.sh
```

This one command runs migrations and owns both processes on the admin side.
The public API remains a separate deployment with no `/admin/*` routes.
For this dedicated deployment, CORS is derived from the validated
`INROAD_ADMIN_APP_URL`; do not set the public API's `ALLOWED_ORIGIN` to make
the admin panel work.

Then hit the API directly:

```bash
curl "http://127.0.0.1:8000/health"
```

Interactive API docs are at <http://127.0.0.1:8000/docs>; the product UI is
`inroad-web`.

## Running tests

```bash
uv run pytest
uv run pytest tests/test_research.py -v
```

`DATABASE_URL` and `REDIS_URL` must be set. Database tests create and
migrate a dedicated test database named by `API_TEST_DB_NAME` (default
`inroad_test`), each test inside a rolled-back transaction. When another
stack shares the machine, give the run its own database and Redis DB, e.g.
`API_TEST_DB_NAME=<disposable db> REDIS_URL=redis://localhost:6379/7 uv run pytest`.

No network is touched: `tests/conftest.py` blanks every provider key
(LLMs, Olostep, Apollo, Google/Gmail) and `INROAD_SOURCING_BASE_URL`, and
refuses any DNS lookup of a non-loopback name and any non-loopback
connection, so a missing mock fails instead of calling a provider. Sourcing
calls are tested against `httpx.MockTransport`; the dossier v2 contract
fixture in `tests/contract/` is shared with `inroad-sourcing`.

The tests below cover the legacy orchestrator. `test_services.py` drives a real `httpx.AsyncClient`
over an `httpx.MockTransport`, so the service code runs exactly as it does in
production and only the socket is fake. Each tool gets a happy path plus a
failing case and, where it matters, a slow one.

**`test_research.py` is the file that proves the README's claims**, by making
each one falsifiable:

| Test | What breaks it |
| --- | --- |
| `test_all_three_tools_run_concurrently` | Three 0.30s tools must finish in under 0.60s. Awaiting them in sequence lands at ~0.90s and fails. |
| `test_one_failing_tool_does_not_take_down_the_others` | Deleting the `except Exception` in `_run_tool` makes `TaskGroup` cancel the siblings; homepage and hiring go `None` and this fails. |
| `test_hanging_tool_is_cut_off_at_its_own_budget` | A tool that sleeps 30s must be abandoned at 0.2s while the other two still return. Removing the per-tool `asyncio.timeout()` hangs the test. |
| `test_overall_timeout_backstops_a_tool_that_ignores_its_budget` | Proves the second timeout layer independently of the first. |
| `test_second_call_within_ttl_skips_all_http` | Counts calls to each tool. A cache that returns the right answer but still refetches passes a naive test and fails this one. |
| `test_all_three_failing_still_returns_a_dossier` | `run_research` must never raise, whatever the tools do. |

That table is the actual specification. The concurrency claim at the top of
this README is not a comment, it's an assertion that fails the build.

## Environment variables

These are the legacy research tool's settings (`app/core/config.py`). The
app itself also needs `DATABASE_URL`, `REDIS_URL`, `JWT_SECRET` and
`FERNET_KEY`, and the sourcing settings are in "Sourcing and service-token
settings" above. See `.env.example` for the full list.

| Variable | Default | Controls |
| --- | --- | --- |
| `SERVICE_TIMEOUT` | `5.0` | Per-tool deadline in seconds. The one that matters — each of the three lookups gets its own `asyncio.timeout()` of this length. |
| `TOTAL_TIMEOUT` | `12.0` | Backstop on the whole request. Keep it well above `SERVICE_TIMEOUT`. |
| `CONNECT_TIMEOUT` | `3.0` | httpx connect timeout. Short on purpose so an unroutable host fails fast instead of eating its full service budget. |
| `USER_AGENT` | `inroad-api/1.0 …` | Sent on every outbound request. Some sites block default client UAs. |
| `MAX_NEWS_ITEMS` | `6` | Headlines kept from the news feed. |
| `MAX_HOMEPAGE_BYTES` | `2000000` | HTML is truncated to this before parsing, so one enormous page can't eat the process. |
| `LOG_LEVEL` | `INFO` | `DEBUG` logs per-tool timings. |
| `CACHE_TTL_SECONDS` | `3600` | How long a dossier stays servable without refetching. `0` effectively disables the cache. |
| `HISTORY_LIMIT` | `20` | Entries kept in the in-memory run history. Oldest are dropped past the cap. |
| `ALLOWED_ORIGIN` | `http://localhost:3000` | Origin allowed through CORS, i.e. where a separately-hosted frontend runs. |
| `NEWS_RSS_TEMPLATE` | Google News RSS | Overridable endpoint; handy for pointing tests at a fixture. |
| `GREENHOUSE_API` | Greenhouse boards API | As above. |
| `LEVER_API` | Lever postings API | As above. |
| `PORT` | `8000` | Read by the Dockerfile's `CMD`, for platforms that inject it. |

The legacy tool's news and hiring lookups are keyless (Google News RSS, the
public Greenhouse and Lever board APIs); the rest of the app uses LLM,
Olostep (legacy path only), Apollo/Hunter and Gmail credentials as
described in `.env.example`.

## Deployment

Not deployed anywhere yet. The container is the deployment artifact, and the
`Dockerfile` is written but **has not been built or run** — the Docker daemon
wasn't available on the machine this was developed on, so treat the commands
below as unverified until you run them once.

```bash
docker build -t inroad-api .
docker run --rm -p 8000:8000 inroad-api
curl http://127.0.0.1:8000/health
```

Override any setting at run time:

```bash
docker run --rm -p 8000:8000 -e SERVICE_TIMEOUT=8 -e LOG_LEVEL=DEBUG \
  inroad-api
```

The image is `python:3.12-slim`, installs dependencies from `uv.lock` via
`uv sync --frozen`, copies `app/`, and drops to a non-root user. `CMD` is in
shell form so `$PORT` expands, which is what Render, Railway and Fly.io
inject.

For **Render**: new Web Service, point it at the repo, environment Docker,
health check path `/health`, and set any env var you want to override. For
**Fly.io**: `fly launch --no-deploy` then `fly deploy` — the generated
`fly.toml` needs `internal_port = 8000`.

The container holds no volumes, but the app needs Postgres and Redis and a
separate worker process (same image, `arq app.jobs.worker.WorkerSettings`).

## What the original prototype did not do (on purpose)

> Prototype-era notes. The app now has Postgres, Redis, LLM calls and a
> streamed research route; the in-memory cache and history below are used
> only by the legacy research path.

- No streaming (that's async generators, a separate module)
- No LLM calls, no agent framework, this is the raw primitive underneath both
- **No database. The cache and history live in process memory on purpose.**

That last one has consequences worth stating outright, because they are known
limitations and not oversights:

- **Both reset on restart.** Restart the server and the cache is cold and the
  history is empty. `--reload` in development means this happens on every file
  save.
- **Neither is shared between processes.** Run more than one worker
  (`--workers 4`, or several containers behind a load balancer) and each gets
  its own independent cache and its own partial history. `/api/research/history`
  will return whatever the process that happened to serve your request knows
  about, which is not the full picture.
- **Nothing is bounded by memory, only by count.** `HISTORY_LIMIT` caps
  entries, but the cache grows with the number of distinct domains looked up
  within the TTL. Fine for a single-user tool, not for an open endpoint.

Swapping either for Redis is a contained change — `cache.py` and `history.py`
are separate modules precisely so the orchestrator never has to know which one
it's talking to.

Also skipped: no rate limiting, no `robots.txt` handling, no cache-invalidation
endpoint (wait out the TTL or restart), and the hiring detection is a heuristic
— it finds Greenhouse and Lever boards reliably and falls back to
keyword-matching a careers page, which will miss companies on other ATS
platforms.

## Contributing

All work goes through `staging`: branch from it and open pull requests into it. `main` is production and only receives merges from `staging`. See [CONTRIBUTING.md](CONTRIBUTING.md) for the full flow, branch naming, and the checks to run before you push.

## Possible next steps (prototype era)

- Stream results back as each tool finishes instead of waiting for all three
  (async generator + Server-Sent Events)
- Swap the three services into MCP tools with no changes to their internals
- ~~Add response caching for repeated domain lookups~~ — done, see
  `services/cache.py`
- Move the cache and history behind Redis so they survive restarts and are
  shared across workers
- Surface `from_cache` and the history list in the bundled UI (the API already
  returns both)

## Project layout

```
inroad-api/
├── app/
│   ├── main.py        # FastAPI app, middleware, router registration
│   ├── routers/       # HTTP only: auth, profile, resume, companies, research, people, outreach, connections, settings, health
│   ├── services/      # business logic, incl. sourcing_client.py, sourcing_research.py,
│   │                  #   research_jobs.py, match_discovery.py, connectors/ (Apollo, Hunter, Gmail)
│   ├── pipelines/     # LangGraph match graph and its nodes
│   ├── jobs/          # arq worker (worker.py) and match_companies
│   ├── schemas/       # Pydantic request/response models, incl. sourcing.py (dossier v2)
│   ├── db/            # the only SQL, every user-data query filtered by user_id
│   ├── models/        # SQLAlchemy models
│   ├── core/          # settings, auth, service_tokens.py, llm/ (BaseLLMProvider)
│   ├── utils/         # domain normalization, http client, safe_transport.py
│   └── static/        # the legacy prototype page
├── alembic/versions/  # migrations
├── scripts/           # dev.sh, generate_service_keypair.py, malware scan
├── tests/             # pytest suite, tests/contract/ shared with inroad-sourcing
├── .env.example
├── docker-compose.yml
├── Dockerfile
└── pyproject.toml, uv.lock, pytest.ini, alembic.ini
```
