# Explore an industry (API side)

introlee-sourcing builds one package per industry each day and publishes it
(`introlee-sourcing/app/pipelines/industry_explore/`, `GET /v1/industries`).
This side copies each newer version into our own tables and serves the
Explore pages from that copy, so a page never waits on sourcing and never
mixes two versions. The data is public: no user id in these tables.

## The copy (LLD step 8)

`jobs/copy_industries.py`, cron at 06:20, 12:20 and 18:20 UTC (after
sourcing's 03:15 refresh; later runs catch a held version approved by hand).
Off unless `INROAD_EXPLORE_COPY_ENABLED=true`, and a no-op without
`INROAD_SOURCING_BASE_URL` and the A-03 key. Sourcing's
`SIGNAL_READ_CALLERS` must list `inroad-api` (scope `signals:read`).

- `services/copy.py` reads the version list, then only the industries newer
  than ours. Each industry is replaced in its own transaction; one that
  fails is logged and retried next run, the others still copy.
- `db/industries.replace` locks the industry row and never writes an older
  or equal version, so two copies racing cannot step back.
- `industry_companies` is replaced. `industry_events` only grows (same key,
  same event). A problem a newer version drops stays, `active = false`, so
  a saved link opens with "no longer updated".

## The pages (LLD steps 10 and 11)

`app/journeys/explore/routes.py`, signed-in users only:

| Route | What it reads |
|---|---|
| `GET /api/explore` | Every copied industry with its counts |
| `GET /api/explore/{industry}` | Sub-industry counts (null is "not known yet"), problems, companies, primer ready |
| `GET /api/explore/{industry}/problems/{problem}` | Approaches with their companies, software fit, the rest |
| `GET /api/explore/{industry}/people` | Founders, leaders, investors, communities |
| `GET /api/explore/{industry}/moving?kind=&before=` | The feed, last 30 days first, `older_before` for the next window |
| `GET /api/explore/{industry}/primer` | Sections with source numbers, sources, courses |
| `POST /api/explore/ask` | A question (300 chars, never stored) to a page: word match on problems, then industries and sub-industries; "hiring", "funding" or "launches" adds the filter. No match answers `not_covered` with the industries we have |

Saved and followed items are not Explore's: `app/routers/saved.py`
(`/api/saved`), any journey may use them.

## Not built yet

The one model call for questions with no matching word, matching the
onboarding industry to the six, the suggested goal, and Explore on Home
(LLD steps 9, 13 and 16 to 18).
