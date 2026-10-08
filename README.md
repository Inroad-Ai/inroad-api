# Inroad API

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
full three-repo Quickstart.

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
A **separate process**, the arq worker, is what actually watches that queue
and runs the graph. Without it, the job just sits in Redis forever - not
stuck, not slow, never started - and the frontend polls a run that
structurally cannot ever complete.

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

Then open <http://127.0.0.1:8000> for the UI, or hit the API directly:

```bash
curl "http://127.0.0.1:8000/api/research?domain=stripe.com"
curl "http://127.0.0.1:8000/api/research/history"
curl "http://127.0.0.1:8000/health"
```

Interactive API docs are at <http://127.0.0.1:8000/docs>.

URLs are accepted and normalized, so `?domain=https://www.Stripe.com/pricing`
and `?domain=stripe.com` do the same thing.

## Running tests

```bash
source .venv/bin/activate
pytest                    # 41 tests, ~2.9s
pytest -v                 # per-test names
pytest tests/test_research.py -v
```

No network is touched. `test_services.py` drives a real `httpx.AsyncClient`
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

All optional; the defaults in `app/config.py` are what runs if you never
create a `.env`. See `.env.example`.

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

No API keys anywhere. News comes from Google News RSS and hiring from the
public Greenhouse and Lever board APIs, all keyless.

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

The app is stateless with no volumes and no database, so horizontal scaling is
just running more instances.

## What this project does not do (on purpose)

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

## Possible next steps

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
│   ├── main.py                # FastAPI app + routes only, no logic
│   ├── config.py              # timeouts, env vars, constants
│   ├── models/dossier.py      # CompanyDossier, HomepageResult, NewsResult, HiringResult
│   ├── services/
│   │   ├── homepage.py        # fetch_homepage()
│   │   ├── news.py            # fetch_news()
│   │   ├── hiring.py          # check_hiring()
│   │   ├── cache.py           # TTLCache - in-process, keyed by domain
│   │   ├── history.py         # RunHistory - in-process, capped, newest first
│   │   └── research.py        # run_research() - the orchestrator, TaskGroup lives here
│   ├── utils/
│   │   ├── http_client.py     # shared httpx.AsyncClient
│   │   └── domain.py          # domain normalization and validation
│   └── static/index.html      # single-page UI, vanilla JS fetch, no build step
├── tests/
│   ├── conftest.py            # resets cache + history between tests
│   ├── test_services.py       # unit tests per tool, mocked slow/failing case each
│   ├── test_research.py       # orchestrator: concurrency, partial failure, timeouts
│   └── test_cache_history.py  # TTL expiry, call-count proof, /api/research/history, CORS
├── .env.example
├── pyproject.toml
├── uv.lock
├── pytest.ini
├── Dockerfile
└── README.md
```
