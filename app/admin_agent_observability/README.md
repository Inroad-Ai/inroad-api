# Admin agent observability

Admin pages for the agents service: every agent job, its steps, and each model
call with its full input and output, tokens, cost and time. An admin can also have
finished chats scored by models of their choice, and download the result as a PDF.
All of this feature's inroad-api code lives in this folder.

## Routes (admin deployment only)

| Route | What it returns |
|---|---|
| `GET /admin/agent-observability/runs` | Agent jobs, newest first, with filters and a cursor |
| `GET /admin/agent-observability/runs/{job_id}` | One job: what was asked, what came back, the step tree |
| `GET /admin/agent-observability/calls/{call_id}` | One model call: messages sent, answer, tools offered |
| `GET /admin/agent-observability/usage` | Calls, failures, tokens, average and slowest call time, grouped by day, model, agent, job kind, journey, role or key |
| `GET /admin/agent-observability/failures` | Model calls that failed |
| `GET /admin/agent-observability/users/{user_id}` | One person's totals and jobs |
| `GET /admin/agent-observability/people` | People with agent work, found by part of a name or email |
| `GET /admin/agent-observability/users/{user_id}/goals` | One person's goals, plus work tied to no goal |
| `GET /admin/agent-observability/threads?user_id=` | Their threads (chats and goal runs) with titles; `goal_id` or `no_goal=true` narrows them |
| `GET /admin/agent-observability/threads/{thread_id}?user_id=` | One thread's turns: asked, answer, agents, data calls (what was sent and came back, secrets hidden by inroad-agents) and model calls, with its parent chat and child runs |
| `GET /admin/agent-observability/evals/runs` | Eval runs, newest first; `/{run_id}` is one with its cases |
| `GET /admin/agent-observability/evals/compare`, `/evals/trend` | Two runs case by case; pass rate over time |
| `GET /admin/agent-observability/evals/report?run=` | The chosen runs (up to 8) as one PDF; with none, the newest run of each judge model |
| `GET /admin/agent-observability/evals/judge` | Which providers can judge, which have a saved key, and whether one is running |
| `POST /admin/agent-observability/evals/judge/models` | The models a key can use |
| `POST /admin/agent-observability/evals/judge` | Starts an evaluation with one to four models |
| `GET /admin/agent-observability/evals/judge/batches/{batch_id}` | How far it is |

The person view goes person, goal, threads, turns. Thread and turn ids are
internal keys for links; the panel shows titles, names and emails instead.

Each route reads inroad-agents `/v1/observability/*` with the admin service key
(scope `observability:read`) and records the view in the admin audit log
(action `runs.view`, operation `agent_runs.<name>`).

The record itself is in LangSmith; inroad-agents reads it from there and nothing is kept in
a database of ours. It holds user ids only: `names.py` adds each name and email from the
person's account, and searches by them.

## Running an evaluation

inroad-agents does the work (its `evals/judge`), with the scope
`observability:evaluate`. An API key typed in the panel is passed on for that one
request: it is not stored, logged, audited or returned here. The audit log keeps who
started it, the providers and models, and whether a key was typed (action `evals.run`),
including a start that failed.
Reading the setup and the progress is not audited: a page asks every few seconds and
neither holds anyone's data.

The PDF (`report.py`, `pdf.py`) uses the PDF's built-in fonts, which hold Western
European letters. Others, such as Urdu or emoji, are shown as `[?]` with a note.

## Access

The admin needs `runs.read` and the support role or above (`access.py`).
Viewers are refused because these pages show full model content. Running an
evaluation also needs `evals.run` (operator or above), because it spends model credit.

## Settings

`INROAD_AGENTS_BASE_URL` (`app/core/settings.py`): the inroad-agents base URL.
Empty turns these pages off (they answer 503).

inroad-agents must trust the admin deployment's public key in
`SERVICE_AUTH_TRUSTED_ISSUERS` (issuer and subject `inroad-admin`); its
`OBSERVABILITY_CALLERS` default already allows `inroad-admin`.

## Files

- `router.py`: HTTP routes. `service.py`: peer calls, validation and audit.
- `schemas.py`: response shapes. `access.py`: who may read.
- `names.py`: names and emails for the pages.
- `report.py`: what the evaluation report says. `pdf.py`: draws it.
- `identity.py`: name and email sent to agents, which hides them from its record.
