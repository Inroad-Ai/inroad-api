# CLAUDE.md

This file defines how you work in this repository. Read it before making any
change. If something you're about to do conflicts with this file, stop and
follow this file, or ask if the conflict seems like it should override these
rules.

## What this project is

Inroad. A platform for people job hunting who have decided the job board is a
dead end: build a profile once, and the platform finds companies that fit,
researches each one properly, and drafts outreach that sounds like a real
person did the homework. This repo is the FastAPI backend, one of five
repos under the `Inroad-Ai` GitHub org:

- `inroad-api` (this repo) — FastAPI backend plus its arq worker: users,
  auth, profile and resume, personalized workflows (matching and ranking,
  saved companies, outreach, Gmail, Apollo/Hunter enrichment). The only API
  the web calls.
- `inroad-web` — Next.js frontend (App Router). Talks only to `inroad-api`.
- `inroad-sourcing` — FastAPI service plus its arq worker that reads the
  outside world: company discovery, crawling, Olostep, LLM extraction with
  evidence, ATS job boards, public people, news and signals. Owns the
  `sourcing` Postgres schema. Never holds user data. Called by this repo,
  and by `inroad-intelligence` for the signal feed only, with an Ed25519
  service token.
- `inroad-intelligence` — FastAPI service plus its arq worker, port 8002:
  matching and recommendation. Today the opportunity feed: reads sourcing's
  public signal feed, scores it against opted-in users' profile snapshots,
  keeps matches with their reasons. Owns the `intel` schema. Called only by
  `inroad-api`; calls only `inroad-sourcing`.
- `inroad-docs` — architecture docs, project history, local full-stack
  setup, and the enforceable rules this file mirrors

`inroad-docs`'s `docs/architecture/system-architecture.md` is the
current-state reference for how the services fit together;
`docs/architecture/sourcing-migration.md` has the migration detail, flags and
open gaps. Read them before changing anything that crosses a service
boundary.

This file is a repo-scoped copy of the canonical `CLAUDE.md` in
`inroad-docs`. If the two ever drift, `inroad-docs`'s copy is the one to
trust and this one needs updating, flag it rather than picking whichever is
more convenient.

Reference `inroad-docs`'s `docs/project-overview.md` for the full
architecture rationale, including why each piece of the stack was chosen
over its alternatives. `inroad-docs`'s `docs/code-standards.md` holds the
code-level standards: KISS/DRY/YAGNI, one file one job, the six-layer
backend split, pipeline node and arq job conventions, hooks and utils
organization, naming, error handling, types, pagination, and the checklist
to run before calling anything done. Read it before writing any code, not
just at the start of the project, before every task. Clone `inroad-docs` as
a sibling of this repo if you don't already have it locally.

## How we work

Step by step. One piece finished properly beats several pieces half-built.
Don't start a second piece of work before the current one is committed and
passing its tests.

`inroad-docs`'s `project-overview.md` is the project's memory across
sessions, not a one-time planning doc. If a session in this repo makes a
real architectural decision, adds a table, changes an API shape, picks a
library that wasn't already listed, that gets written back into
`project-overview.md` in `inroad-docs` before the session ends. An
undocumented decision did not happen as far as the next session is
concerned. Don't let the document drift stale while the code moves on.

If a plan for the current session would contradict something already
decided in `project-overview.md`, stop and say so explicitly instead of
quietly building the new thing. Reversing a prior decision is fine, doing it
silently is not.

## Architecture rules, non-negotiable

**Six-layer split (`app/`):**
- `routers/` — HTTP only. Parse request, call a service, return response. No
  business logic. No direct DB calls. No long-running work happens inside a
  request, a route that kicks off a research or outreach run creates a job
  and returns immediately.
- `services/` — business logic. Should not know it's running behind FastAPI.
- `pipelines/` — LangGraph graph definitions and nodes for the research and
  outreach agents. A node calls a service or the shared LLM provider
  interface, never Postgres or Olostep directly.
- `schemas/` — every request/response gets a Pydantic model here. Nothing
  crosses a router boundary without one.
- `db/` — the only layer allowed to touch Postgres directly. Services call
  db/, never the reverse. Routers never touch db/ directly. Every query here
  against a user-data table filters by `user_id` explicitly, no exceptions,
  this is the actual authorization boundary (see Database rules).
- `core/` — config, logging, auth verification, the shared `BaseLLMProvider`
  interface.

If you're unsure which layer something belongs in: does it know about HTTP?
routers/. Does it know about SQL? db/. Does it define a graph or a node?
pipelines/. Otherwise, services/.

## Research and matching go through inroad-sourcing

By default this repo does not crawl or extract company data itself:

- `INROAD_RESEARCH_BACKEND=sourcing` (default): company research is a
  sourcing run (`POST /v1/company-research` with `max_age_seconds` reuse,
  then `GET .../{id}/dossier`, dossier v2), mapped into the company record,
  with the user's own Apollo/Hunter overlay applied here.
  `INROAD_MATCH_DISCOVERY_BACKEND=sourcing` (default): matching Stage A is
  sourcing's `/v1/company-discovery`; Stage B ranking
  (`services/match_discovery.py`) stays here. `legacy` on either selects the
  old in-API Olostep/LLM path. Neither backend falls back to the other.
- `INROAD_RESEARCH_ORCHESTRATION=job` (default): the streamed research route
  enqueues `complete_company_research` on this repo's arq queue and replays
  the job's progress log from Redis, so the browser can reconnect
  (`X-Inroad-Research-Resumable: 1`). The API worker
  (`arq app.jobs.worker.WorkerSettings`, running `complete_company_research`
  and `match_companies`) is therefore required for research as well as
  matching.
- `services/sourcing_client.py` is the only way to call sourcing. It signs
  every call with a short-lived Ed25519 service token
  (`core/service_tokens.py`), configured by `INROAD_SOURCING_BASE_URL` and
  `INROAD_SERVICE_TOKEN_ISSUER` / `_KEY_ID` / `_PRIVATE_KEY` /
  `_LIFETIME_SECONDS` (keypair from `scripts/generate_service_keypair.py`;
  the public key goes into sourcing's `SERVICE_AUTH_TRUSTED_ISSUERS`). Empty
  leaves sourcing unconfigured.
- Only a domain and a request id cross for research; for discovery at most
  4 target roles, 6 generic skill terms, a city and a remote flag. Never
  send sourcing a `user_id`, resume or profile text, saved companies, or
  Apollo/Hunter results; the user's saved companies are filtered out here
  after discovery.

## Opportunity alerts go through inroad-intelligence

`inroad-docs`'s `docs/architecture/opportunity-feed.md` is the design. Here:

- `user_settings.opportunity_alerts_enabled` (default false) is the opt-in.
  While it is false nothing about the user crosses to intelligence.
- `jobs/sync_opportunities.py` (cron, every 10 minutes, fixed job id) runs
  `services/opportunity_sync.py`: pushes each opted-in user's snapshot when
  its hash changes (`opportunity_snapshots`, no foreign key to users, so a
  deleted account still gets its copy deleted there), deletes the copy of
  anyone no longer opted in, pulls new matches into `notifications` from the
  cursor in `sync_cursors`, and forwards what users did with them
  (`feedback_version` ahead of `feedback_synced_version`).
- The snapshot is target roles, skills, location, work preference, saved
  company domains, years worked (a number from `match_fit`) and the country
  codes the user left out (`services/opportunity_sync.py`'s
  `build_profile`). Never resume text,
  work history, name or contact details.
- `services/intelligence_client.py` is the only way to call intelligence,
  signed with the same A-03 key as sourcing calls
  (`INROAD_INTELLIGENCE_BASE_URL`; empty makes the sync a no-op).
- `/api/notifications` (list with cursor, unread count, mark seen, actions)
  reads only this repo's tables, so the list works while intelligence is
  down.

## Admin deployment

The same image runs twice. Public: `INROAD_ADMIN_ENABLED=false`, and the
`/admin/*` router is never registered. Admin (port 8003 locally,
`scripts/admin-dev.sh`): flag on, its own `INROAD_ADMIN_JWT_SECRET`, its own
Ed25519 key signing as `inroad-admin`, and its own arq queue and worker
(`app/jobs/admin_worker.py`). Settings refuse to start if the admin secret or
key equals the public one.

- Admin code lives only in `app/core/admin_*`, `app/routers/admin/`,
  `app/services/admin/`, `app/db/admin/`, `app/schemas/admin/` and
  `app/jobs/admin_*`. `app/db/admin/` holds the only cross-user queries, and
  `tests/admin/test_admin_boundary.py` fails if anything else imports it.
- Every route declares a permission from `app/core/admin_permissions.py`,
  the single role matrix. The UI only hides what `/admin/me` disallows.
- Every user-data read and every write records one `admin_audit_events` row
  through `app/db/admin/audit_events.record`, committed with the change; a
  write that calls sourcing or intelligence is audited before the call.
- Sourcing and intelligence are reached only through
  `services/admin/service_client.AdminPeerClient` on `/internal/admin/*`.

## Database rules

- PostgreSQL only, accessed through SQLAlchemy 2.0 async plus asyncpg.
- Every schema change is a migration file in `alembic/versions/`, committed
  to git. Never a manual change against the database, and
  `Base.metadata.create_all` is never called anywhere, migrations are the
  only path from empty schema to current schema.
- Every table holding user data has a non-nullable `user_id` column from its
  first migration, not added later.
- There is no Row Level Security backstop in this architecture. The
  database itself does not enforce who can read what, the service and db
  layers do. That means every query in `db/` against a user-data table
  filters by `user_id` explicitly, with no exceptions. A query missing that
  filter is a security bug, not a style issue, treat it as one in review.
- `research_runs`, `pipeline_runs`, and `pipeline_steps` exist from the
  first migration that needs a background job, not added after the fact.
  Every LangGraph run writes to these as it executes, not just at
  completion.

## Secrets

- The JWT signing secret and the Fernet encryption key are two independent
  secrets, generated separately. Never derive one from the other. A leak of
  one must not compromise the other.
- The Ed25519 service-token signing key (`INROAD_SERVICE_TOKEN_PRIVATE_KEY`;
  this repo signs, `inroad-sourcing` verifies) is a third independent
  secret. Never derive it from `JWT_SECRET`. Only this repo holds the
  private key; `inroad-sourcing` and `inroad-intelligence` hold only its
  public key.
- Real secrets live in `.env` only, never committed. See "What's tracked vs
  local only" below.

## LLM and pipeline rules

- One interface, `BaseLLMProvider`, for all model calls in this repo
  (resume parsing, outreach drafts, and the legacy research and
  match-discovery paths). Any LangGraph node that needs a model call goes
  through it. Never call the OpenAI or Anthropic SDKs directly from a node
  or a service, that's how a codebase ends up with two generations of
  client code doing the same job.
- Research extraction LLM calls live in `inroad-sourcing`, behind its own
  provider interface and per-run budget. The sourcing-backed research path
  makes no model call in this repo.
- Resume parsing always runs on the platform key, on
  `RESUME_PARSE_LLM_PROVIDER` (default `gemini`, so `GEMINI_API_KEY` must be
  set). It is never routed to a user's key.
- Every billable model call records an `llm_usage_events` row with a
  `purpose` (`services/llm_usage.py`). The admin AI usage page groups by
  purpose and always shows `resume_parse` and `career_arc_parse`. The Career
  Arc reader (`jobs/parse_career_arc.py` on `upstream/main`) must record its
  calls as `career_arc_parse`. It reads sections concurrently, so write each
  event in its own short session, as `_record_failed_attempt` does. Never
  flush the job's shared session from parallel tasks.
- Outreach drafting resolves a provider per request via
  `services/llm_resolver.require_llm_provider(purpose)`: a user's own
  assigned key (stored encrypted in `connections`, mapped per purpose in
  `llm_assignments`) overrides the platform default for that user only. A
  deleted key falls back to the default. A rejected key is marked `invalid`
  and every later call fails with `llm_user_key_rejected` until the user
  updates it or clears the assignment; rate limits and refused requests on a
  user key get their own codes. None of these ever retry on the platform
  key. Shared sourcing research never holds a user key.
- Retries on LLM calls go through tenacity with exponential backoff, not a
  hand-rolled retry loop.
- Long-running pipeline work (research, outreach drafting) runs as an arq
  job, triggered either on demand from a router or on a schedule via arq's
  cron support. It never runs inline inside an HTTP request.
- Resume files are never written to storage. Extract text in process
  (pdfplumber or python-docx), parse into structured fields with the LLM,
  validate against a Pydantic model, discard the file and the raw text.
  Only the validated structured object gets persisted.

## Email

- Gmail API via OAuth with the `gmail.send` scope. Never SMTP with app
  passwords, that path is explicitly rejected, see `inroad-docs`'s
  `project-overview.md` for why.

## API client

`inroad-web` calls this backend exclusively through a generated typed
client in its `lib/api-client/`. If a router or schema changes here,
confirm `/openapi.json` still reflects reality, that's what the frontend's
client is regenerated from, and flag that the frontend needs to regenerate
it (`pnpm generate-api-client` or equivalent) in its own repo.

## Naming conventions

- Python: snake_case, files and variables.
- Database: snake_case, plural table names (`profiles`, `research_runs`,
  `pipeline_steps`).
- Env vars: `INROAD_` prefix for anything custom.

## What not to build without being asked

The following are already decided and in scope, they are not exceptions to
ask about: arq and Redis for background jobs, LangGraph for pipeline
orchestration, pgvector for matching. Build these as part of the feature
that needs them.

Still out of scope until a specific, evidenced reason says otherwise:
step-level workflow durability tools (Inngest, Temporal, or a hand-rolled
per-step retry system beyond what arq's job-level retry gives you), Apache
Tika or any second resume-parsing path, a second LLM client implementation
alongside `BaseLLMProvider`, self-hosted infrastructure of any kind
(database, Redis, object storage), multi-mailbox or shared email-sending
infrastructure beyond a single user's own Gmail OAuth connection, a tracing
stack beyond structured logging plus the `pipeline_runs` / `pipeline_steps`
tables. Don't add infrastructure ahead of the feature that needs it.

## Ambiguity

If a requirement is genuinely unclear, or a decision would lock in something
structural (a new top-level folder, a new dependency, a new external
service), ask before proceeding rather than guessing. Small implementation
details don't need to be asked about, pick the reasonable default and note
the assumption.

## Testing

Run the existing test suite before committing. Tests exercise real service
and pipeline code against a fake socket, `httpx.MockTransport`, never the
real network and never a manual live-API script run by hand. A test file
that only works when run manually against a live API key is not part of the
suite.

Database tests run against `API_TEST_DB_NAME` (default `inroad_test`),
migrated by Alembic, each test in a rolled-back transaction. `DATABASE_URL`
and `REDIS_URL` must be set; when another stack shares the machine, use a
disposable database and a spare Redis DB, e.g.
`API_TEST_DB_NAME=<disposable db> REDIS_URL=redis://localhost:6379/7 uv run pytest`.
`tests/conftest.py` blanks every provider key and `INROAD_SOURCING_BASE_URL`
and refuses any non-loopback DNS lookup or connection, so a missing mock
fails instead of calling a provider. Never weaken it.

Confirm `/openapi.json` still reflects reality before committing, it's what
the frontend's typed client is generated from.

## What's tracked vs local only

Tracked in git, every one of these must exist in this repo:
- All source code in `app/`
- `alembic/versions/` (every migration file, always)
- `.env.example` (the template, with placeholder values, never real secrets)
- `Dockerfile`, `pyproject.toml`, `uv.lock`, config files (`pytest.ini`,
  `alembic.ini`, etc)
- `CLAUDE.md`, `README.md`

Never tracked, local only, confirm these are in `.gitignore`:
- `.env` (the real one, with real values, actual secrets)
- `.venv/`, `__pycache__/`, `.pytest_cache/`

Before the first commit, run `git status` and confirm nothing in the "never
tracked" list above shows up as staged. If `.env` ever gets accidentally
committed, that's not something to fix with a follow-up commit, the secret
is already in git history at that point, flag it immediately rather than
quietly patching forward.

## Git workflow

Commit after every completed fix or change, not in one large batch at the
end of a session. Each commit should represent one logical, working change;
the repo should be in a working state at every commit, not just at the end.
A change that also needs frontend work (a new endpoint plus the UI that
calls it) is a separate commit and PR in `inroad-web`, not something to fold
into this repo.

Before every commit:
1. Run the relevant test/build check (see Testing above).
2. Confirm no `.env` file, secret, or credential is staged.
3. Confirm no debug `print()` statements were left in.

Commit message rules:
- Plain, direct, written like an engineer describing what changed and why,
  not like generated documentation.
- Format: short imperative summary line (under ~60 chars), blank line, then
  1-3 sentences of context if the change isn't self-explanatory. No summary
  line needed to restate the obvious.
- No em-dashes. No emojis. No exclamation points.
- Never include any reference to Claude, Anthropic, AI, "generated," or any
  tool attribution anywhere in the commit message. No "Co-Authored-By"
  trailer referencing an AI. Commit messages read exactly as if a human
  engineer wrote them, because they should.
- Bad example: "feat: add routers layer 🤖 Generated with Claude Code"
- Good example: "restructure backend into routers/services/schemas/db layers"

Push after each commit unless told otherwise, don't let work sit unpushed
across a session.

## Code comments

`inroad-docs`'s `docs/code-standards.md` §8 covers what a comment should say
(why, not what). This covers how many and how long, which is the part that
actually goes wrong.

**The default is no comment.** Clear names and small functions are the
first tool; a comment is what's left when those genuinely can't carry the
meaning. Adding a comment to every block is not thoroughness, it's noise,
and it ages badly because nobody updates it.

Write one only when not knowing the fact would cause a bug, or would lead
someone to "fix" correct code into broken code. Concretely, that's:

- A non-obvious constraint in a library or the runtime (an ORM flag that
  has to be set, a function that signals by throwing, a type the migration
  tool won't generate).
- Why a simpler-looking approach was rejected here.
- Why a value that looks arbitrary is that value.
- Why an error is swallowed or treated as recoverable.

**Keep it to one or two lines.** If the explanation needs a paragraph, it
is design rationale, not a comment. It goes in `inroad-docs`'s
`project-overview.md`, and the code gets a one-line pointer at most.

Do not write:

- Comments that restate the code, the function name, or the type
  signature.
- Module or function docstrings that describe the obvious ("business
  logic for X", "HTTP layer for Y", "routers stay thin and call these").
  A module with a self-evident name needs no docstring.
- Migration or phase history in code ("Phase 4: this moved off Supabase").
  That is what `project-overview.md`'s build log is for. Code describes
  how things are now, not how they got here.
- Apologetic, tentative, or chatty asides. A comment is a technical
  statement, written in the same register as the Voice section below.

If a comment is doing real work, keep it even in a diff that's otherwise
comment-free. Trimming is about removing noise, not hitting a quota.

## Voice, when writing user-facing copy or code comments

Direct, plain, not corporate. No "leverage," "seamless," "revolutionize,"
"AI-powered," "empower." Write like an engineer explaining something to
another engineer. This applies to error messages, comments, and commit
messages alike.
