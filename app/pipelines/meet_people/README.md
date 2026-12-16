# Meet people: finding people (API side)

A meet people goal says who the user wants to meet, why, where, and who to
leave out. This pipeline asks inroad-sourcing to find public people
(`/v1/people-searches`), reads the team pages of the companies it found,
checks and scores the people, looks up the top ones' work emails, and saves
them. Sourcing's half is `inroad-sourcing/app/pipelines/people_search/`.

## The graph

| Node | What it does |
|---|---|
| `send_brief` | Sends the round's brief. `request_id = run_id:round`, so a retried job reuses the search. No user id, name or email. Before round 0: skip names (people the user marked wrong or closed) and the user's own work domain |
| `wait` | Polls sourcing until done; takes its people, plan, notes and usage |
| `team_pages` | Up to 5 companies a round through `/v1/company-people`. Staff whose title fits the plan's roles. Empty pages counted (`team_pages_empty`) |
| `merge_and_gate` | Repeats merged; removed: already in this goal, turned down, on do_not_contact, more than 3 per org. Fewer than 5 and round under 2: another, wider round. Never padded |
| `score` | AI 3, one call, the user's model for `outreach_draft`. Keeps fit 60 and up; a why that names nothing from the quote is replaced by the quote. Without the model, code scores |
| `find_emails` | Top 5, the user's own Apollo, Hunter or Prospeo (shared waterfall). 15 s each, 60 s in all, 2 at once. A 451 opt-out drops the person; the monthly cap stops it |
| `save` | People, sources and the result in one transaction |

## Where things live

| Folder | Holds |
|---|---|
| `jobs/find_people.py` | The arq job, on `run_pipeline_job` |
| `graph/` | One file per node, `build.py` wires them |
| `services/` | The sourcing client, team pages, checks, scoring, emails, runs |
| `schemas/` | What sourcing sends and what this service returns |
| `models/`, `db/` | `person_sources`, `meet_people_results`, and the queries |

People are rows in `people` with no company (`company_id` null,
`role_category` `other`), deduplicated per goal on name and organization.
Job-seeker lists read only people with a company.

Routes: `journeys/meet_people/routes.py`, `/api/goals/{goal_id}/meet-people/search`
(3 a day per user), `/search/latest`, `/search/{run_id}`.

## Tests

`tests/meet_people/`. Sourcing is faked with `httpx.MockTransport`; no test
uses the network.
