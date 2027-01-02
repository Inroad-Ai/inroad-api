<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset=".github/assets/introlee-logo-dark.png">
    <img alt="Introlee" src=".github/assets/introlee-logo-light.png" height="56">
  </picture>
</p>

<h3 align="center">introlee-api</h3>

<p align="center">
  The FastAPI backend for Introlee: accounts, profiles, matching, company research and outreach.
</p>

<p align="center">
  <a href="https://introlee.com">introlee.com</a> ·
  <a href="https://github.com/Introlee/introlee-docs">Docs</a> ·
  <a href="https://github.com/Introlee/introlee-api/issues">Issues</a> ·
  <a href="CONTRIBUTING.md">Contributing</a> ·
  <a href="https://www.devweekends.com/dwosi">DWOSI</a>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-FSL--1.1--Apache--2.0-blue" alt="FSL-1.1-Apache-2.0 license"></a>
  <a href="https://github.com/Introlee/introlee-api/actions/workflows/ci.yml"><img src="https://github.com/Introlee/introlee-api/actions/workflows/ci.yml/badge.svg?branch=staging" alt="CI"></a>
  <a href="https://www.devweekends.com/dwosi"><img src="https://img.shields.io/badge/part%20of-DWOSI-f2a91c" alt="Part of DWOSI"></a>
</p>


The FastAPI backend for Introlee, plus its arq background worker. It owns users,
auth, profiles and resumes, matching and ranking, saved companies, people,
outreach, and is the only API the web frontend calls.

Introlee is for people job hunting who have decided the job board is a dead end:
build a profile once, and the platform finds companies that fit, researches
each one properly, and drafts outreach that sounds like a real person did the
homework.

## How it fits

```
introlee-web (Next.js) ──> introlee-api (FastAPI + arq worker) ──> introlee-sourcing (public company data)
                                     └──> introlee-intelligence (opportunity feed) ──> introlee-sourcing
```

- This repo holds all user data in Postgres and is the only service the web
  ([introlee-web](https://github.com/Introlee/introlee-web)) talks to.
- Company research and match discovery are delegated to
  [introlee-sourcing](https://github.com/Introlee/introlee-sourcing). Sourcing
  never receives user data: research sends a domain and a request id;
  discovery sends at most 4 target roles, 6 generic skill terms, a city and a
  remote flag. Saved companies are filtered out here, after discovery.
- Opportunity alerts come from
  [introlee-intelligence](https://github.com/Introlee/introlee-intelligence),
  only for users who opt in. The snapshot sent is roles, skills, location,
  work preference, saved company domains, years worked and excluded
  countries, never resume text, name or contact details.
- Every call to sourcing and intelligence is signed with a short-lived
  Ed25519 service token (`app/core/service_tokens.py`). This repo holds the
  private key; the other services hold only the public key.

How the services fit together is described in
[architecture overview](https://github.com/Introlee/introlee-docs/blob/main/docs/architecture/overview.md)
in [introlee-docs](https://github.com/Introlee/introlee-docs).

## What it does

- **Auth**: email and password signup with email verification, login,
  refresh and logout, forgot and reset password, Google sign-in
  (`/api/auth`). Rate limited per IP or per user, counted in Redis.
- **Profile and resume**: read and update the profile (`/api/profile`); parse
  an uploaded PDF or DOCX resume into structured fields (`/api/resume/parse`).
  The file is read in process and never written to storage.
- **Company matching**: `POST /api/companies/match` queues a run on the
  worker, which asks sourcing for candidates, ranks them here, and researches
  the top ones. Poll `GET /api/companies/match/{run_id}`.
- **Company research**: `POST /api/companies/research/stream` queues a
  research job and streams its progress from Redis. The stream can be
  reopened after a dropped connection or an API restart.
- **Saved companies**: list, detail, pipeline stage, primary contact, notes,
  ratings, contact search, and overview stats (`/api/companies`).
- **People**: contacts at saved companies, their stage, and enrichment through
  the user's own Apollo or Hunter connection (`/api/people`).
- **Outreach**: LLM drafts run as worker jobs, can be edited, saved as a Gmail
  draft, or sent from the user's own Gmail (`/api/people/{person_id}/outreach`).
- **Connections**: Apollo and Gmail over OAuth, and the user's own API keys
  for Hunter, OpenAI, Groq, ModelScope, Gemini, Grok (xAI) and Claude, encrypted at rest with
  Fernet (`/api/connections`). A user key can be assigned per purpose in
  `/api/settings/llm`; the model is picked from `/api/settings/llm/models`,
  which lists only models Introlee runs (for OpenAI, `gpt-6-luna`).
- **Notifications**: the opportunity feed synced from intelligence every 10
  minutes by a worker cron job (`/api/notifications`).
- **Health**: `GET /health`. Interactive API docs at `/docs`, schema at
  `/openapi.json`.

## Tech stack

- Python 3.11+ (CI and the Dockerfile use 3.12), managed with
  [uv](https://docs.astral.sh/uv/)
- FastAPI 0.115+, Uvicorn, Pydantic 2.9+, pydantic-settings
- PostgreSQL 15 through SQLAlchemy 2.0 (async) and asyncpg, migrations with
  Alembic
- Redis 7 with arq for background jobs and cron; LangGraph for the match
  pipeline
- httpx for outbound calls; PyJWT and bcrypt for auth; cryptography (Fernet)
  for stored keys
- LLM clients behind one `BaseLLMProvider` interface: OpenAI, Groq, Gemini
  (google-genai), Anthropic, ModelScope and xAI (both OpenAI-compatible)
- pdfplumber and python-docx for resume text
- pytest, pytest-asyncio and Ruff for development

## Getting started

### Prerequisites

- Python 3.11 or newer and uv
- Docker, for the local Postgres and Redis in `docker-compose.yml` (or your own
  Postgres 15 and Redis 7)

### Setup

```bash
git clone https://github.com/Introlee/introlee-api.git
cd introlee-api
uv sync                          # creates .venv from uv.lock
docker compose up -d             # Postgres on 5432, Redis on 6379
cp .env.example .env             # then fill in the values below
uv run alembic upgrade head
```

The compose file creates the user, password and database `inroad`, which
matches the `DATABASE_URL` in `.env.example`.

### Configuration

Settings are read from `.env` (`app/core/settings.py` and
`app/core/config.py`). `.env.example` documents nearly all of them; a few
tuning values (`APOLLO_BASE_URL`, `ASHBY_API`, `CONTACT_ENRICHMENT_TIMEOUT_SECONDS`,
`PEOPLE_TIMEOUT_SECONDS`, `MAX_BODY_TEXT_CHARS`) live only in `app/core/config.py`
with working defaults.

**Required**

| Variable | Default | Notes |
| --- | --- | --- |
| `DATABASE_URL` | empty | `postgresql+asyncpg://...`. The app will not import without it. |
| `REDIS_URL` | `redis://localhost:6379` | Must be reachable: the API opens an arq pool on startup. |
| `JWT_SECRET` | empty | Signs access tokens. |
| `FERNET_KEY` | empty | Encrypts stored provider keys. Generate separately from `JWT_SECRET`. |

Generate a Fernet key with
`uv run python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`.

**Sibling services**

| Variable | Default | Notes |
| --- | --- | --- |
| `INROAD_SOURCING_BASE_URL` | empty | Empty means sourcing is not configured. |
| `INROAD_SERVICE_TOKEN_KEY_ID`, `INROAD_SERVICE_TOKEN_PRIVATE_KEY` | empty | Ed25519 signing key. Unset means no service calls. |
| `INROAD_INTELLIGENCE_BASE_URL` | empty | Empty makes the opportunity sync a no-op. |
| `INROAD_ARQ_QUEUE_NAME` | `arq:queue` | Must differ from sourcing's queue on a shared Redis. |
| `INROAD_POSTHOG_ENABLED` | `false` | Product analytics. Off, or on without a project key, sends nothing. |
| `INROAD_POSTHOG_PROJECT_KEY` | empty | PostHog project key. |
| `INROAD_POSTHOG_HOST` | `https://us.i.posthog.com` | PostHog Cloud US. |

Create the keypair with `uv run python scripts/generate_service_keypair.py`.
It prints the private key for this repo's `.env` and the public key entry for
`SERVICE_AUTH_TRUSTED_ISSUERS` in inroad-sourcing (and inroad-intelligence).

Without introlee-sourcing running and both settings above filled in, company
research and matching are unavailable. Auth, profile, saved companies and
people still work.

**Admin panel** (off by default; for a second, private deployment of this code)

| Variable | Default | Notes |
| --- | --- | --- |
| `INROAD_ADMIN_ENABLED` | `false` | Adds the `/admin` routes. Keep it off on the public API. |
| `INROAD_ADMIN_JWT_SECRET` | empty | Signs staff sessions. At least 32 characters, not `JWT_SECRET`. |
| `INROAD_ADMIN_APP_URL`, `INROAD_ADMIN_GOOGLE_REDIRECT_URI` | empty | Where introlee-admin runs, and the staff sign-in callback (`/admin/auth/google/callback`). |
| `INROAD_ADMIN_SERVICE_TOKEN_KEY_ID`, `INROAD_ADMIN_SERVICE_TOKEN_PRIVATE_KEY` | empty | A separate Ed25519 key for reading the other services as `inroad-admin`. |
| `INROAD_ADMIN_DB_ROLE` | empty | Used by the migration: this database role may not change or delete audit rows. |

With it on, the app refuses to start while one of the required ones (all but the last) is empty. Create the first
owner with `uv run python -m scripts.create_admin_owner --email you@example.com --name "Your Name"`;
owners add other staff in the panel.

Staff sign-in is tied to one browser. The admin app keeps a random key in a short-lived
cookie and starts at `/admin/auth/google/start?browser=<SHA-256 of the key>`; the one-time
login code works only when `/admin/auth/exchange` gets that key back as `browser_key`.

**Provider keys** (each feature fails without its key; the rest of the app
does not)

| Feature | Variables |
| --- | --- |
| Resume parsing | `RESUME_PARSE_LLM_PROVIDER` (default `gemini`) and that provider's key, e.g. `GEMINI_API_KEY` |
| Outreach drafts | `LLM_PROVIDER` (default `modelscope`) and its key, unless the user assigns their own |
| Google sign-in, Gmail outreach | `GOOGLE_CLIENT_ID`, `GOOGLE_CLIENT_SECRET`, `GOOGLE_REDIRECT_URI`, `GMAIL_REDIRECT_URI` |
| Verification and reset email | `GMAIL_SENDER_EMAIL`, `GMAIL_REFRESH_TOKEN`. Leave the token empty locally and the link is logged instead. |
| Apollo enrichment | `APOLLO_CLIENT_ID`, `APOLLO_CLIENT_SECRET`, `APOLLO_REDIRECT_URI` |
| Signup lookup and "Found for you" on the profile | Works without keys. `INROAD_GITHUB_TOKEN` (no scopes) and `INROAD_GRAVATAR_API_KEY` raise the providers' hourly limits, about 60 GitHub and 100 Gravatar requests without them. |
| Search by name on the profile | Off by default. Set `INROAD_PROFILE_NAME_SEARCH_ENABLED=true` and `INROAD_TAVILY_API_KEY`. `INROAD_PROFILE_NAME_SEARCH_DAILY_CAP` limits searches a day for all users (2 Tavily credits each). |

All of these are paid or account-bound providers. Other useful settings:
`APP_URL` (frontend, default `http://localhost:3000`), `ALLOWED_ORIGIN` (CORS, one
origin or several separated by commas, default `http://localhost:3000`), `INROAD_TRUSTED_PROXY_HOPS` (set to the
number of reverse proxies when deployed), `LOG_LEVEL`.

### Run

The API and the worker are two processes. Research and matching only happen
in the worker; without it, jobs sit in Redis and never start.

```bash
uv run uvicorn app.main:app --reload --port 8000
uv run arq app.jobs.worker.WorkerSettings
```

Check it with `curl http://127.0.0.1:8000/health`, and open
<http://127.0.0.1:8000/docs> for the API docs.

### Tests

Tests need a running Postgres and Redis, with `DATABASE_URL` and `REDIS_URL`
set (from `.env` or the environment).

```bash
uv run ruff check .
uv run ruff format --check .
uv run pytest
```

Database tests create and migrate their own database, named by
`API_TEST_DB_NAME` (default `inroad_test`), so the Postgres user needs
permission to create databases. Each test runs in a rolled-back transaction.
If another stack shares the machine, use a disposable database and a spare
Redis DB:

```bash
API_TEST_DB_NAME=inroad_test_mine REDIS_URL=redis://localhost:6379/7 uv run pytest
```

The suite never touches the real network. `tests/conftest.py` blanks every
provider key and `INROAD_SOURCING_BASE_URL` and refuses any non-loopback DNS
lookup or connection, so a missing mock fails the test. Outbound HTTP is
tested with `httpx.MockTransport`. `tests/contract/research_dossier_v2.json`
is the dossier contract shared with introlee-sourcing.

### Full stack

To run the API with introlee-sourcing, introlee-intelligence and introlee-web, clone
[introlee-docs](https://github.com/Introlee/introlee-docs) and the other repos as
siblings of this one and use `local/introlee-local.sh up` from introlee-docs. Its
header comment lists the profiles and options.

## Project structure

```
app/
├── routers/     HTTP only: parse the request, call a service, return a schema
├── services/    business logic, provider connectors, sourcing and intelligence clients
├── pipelines/   LangGraph graph and nodes for company matching
├── jobs/        arq worker settings, jobs and cron jobs
├── schemas/     Pydantic request and response models
├── db/          all SQL; every user-data query filters by user_id
├── models/      SQLAlchemy models
├── core/        settings, auth, rate limits, service tokens, llm/ providers
├── utils/       domain normalization, HTTP client, resume text, helpers
└── static/      legacy prototype page (see Known gaps)
alembic/         migrations, the only way the schema changes
evals/matching/  offline evaluation of match quality
scripts/         service keypair generator, malware scan, dev.sh
tests/           pytest suite
```

There is no Row Level Security. The `db/` layer filtering on `user_id` is the
authorization boundary, so a query missing that filter is a security bug.

## Known gaps

- `scripts/dev.sh` runs `docker compose -f ../docker-compose.yml`, a file
  outside this repo. It fails unless one exists in the parent directory.
- The `Dockerfile` copies only `app/`, not `alembic/` or `alembic.ini`, so
  migrations cannot be run from the image. It also starts only the API, not
  the worker.
- `app/static/index.html` is still served at `/static` and calls
  `GET /api/research?domain=`, which no longer exists.
- `INROAD_RESEARCH_BACKEND=legacy` and `INROAD_MATCH_DISCOVERY_BACKEND=legacy`
  keep an older in-API research path (Olostep plus LLM extraction). It is a
  compatibility path; the default is `sourcing`.
- The `GEMINI_MODEL` default in `.env.example` differs from the one in
  `app/core/settings.py`.

## Contributing

Read [CONTRIBUTING.md](CONTRIBUTING.md) for the branch flow (work lands on
`staging`), git hooks and checks. Issues labelled `good first issue` are a
good place to start.

## Security

Report vulnerabilities privately as described in [SECURITY.md](SECURITY.md),
not in a public issue.

## License

Introlee is source-available, not open source. The code is licensed under the [Functional Source License, Version 1.1, Apache 2.0 Future License](LICENSE) (FSL-1.1-Apache-2.0). You may read, run, modify and contribute to it for any purpose except a Competing Use, meaning a commercial product or service that substitutes for Introlee. Two years after each release, that release becomes available under Apache-2.0.

The Introlee name and logo are not covered by the license: see [TRADEMARKS.md](TRADEMARKS.md). Dependency licenses are listed in [THIRD_PARTY_LICENSES.md](THIRD_PARTY_LICENSES.md). Please read the [Code of Conduct](CODE_OF_CONDUCT.md) before contributing.

---

<p align="center">
  <a href="https://www.devweekends.com/dwosi">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://www.devweekends.com/brand/dw-wordmark-white.png">
      <img alt="Dev Weekends" src="https://www.devweekends.com/brand/dw-wordmark-black.png" height="32">
    </picture>
  </a>
</p>

<p align="center">
  <strong>Introlee is part of <a href="https://www.devweekends.com/dwosi">DWOSI</a>, the Dev Weekends Open Source Initiative.</strong><br>
  DWOSI is an initiative of <a href="https://devweekends.com/">Dev Weekends</a>. Free and open to every contributor.
</p>

<p align="center">
  <a href="https://devweekends.com/">Website</a> ·
  <a href="https://www.devweekends.com/dwosi">DWOSI</a> ·
  <a href="https://www.linkedin.com/company/devweekends/">LinkedIn</a> ·
  <a href="https://www.instagram.com/devweekends">Instagram</a> ·
  <a href="https://www.youtube.com/@devweekends">YouTube</a> ·
  <a href="https://discord.gg/Cy7Rgkf4Up">Discord</a>
</p>

<p align="center">
  Maintained by <strong>Abdul Moiz</strong> ·
  <a href="https://github.com/Abdul-Moiz31">GitHub</a> ·
  <a href="https://www.linkedin.com/in/im-abdulmoiz/">LinkedIn</a> ·
  <a href="https://medium.com/@iam-abdulmoiz">Medium</a> ·
  <a href="https://iamabdul-moiz.vercel.app/">Portfolio</a><br>
  <a href="mailto:abdul.moiz@devweekends.com">abdul.moiz@devweekends.com</a> ·
  <a href="mailto:abdulmoiz3140@gmail.com">abdulmoiz3140@gmail.com</a>
</p>
