# Meet people: finding people (API side)

A meet people goal says who the user wants to meet, why, where, and who to
leave out. This pipeline asks introlee-sourcing to find public people
(`/v1/people-searches`), reads the team pages of the companies it found,
checks and scores the people, looks up the top ones' work emails, and saves
them. Sourcing's half is `introlee-sourcing/app/pipelines/people_search/`.

## The graph

| Node | What it does |
|---|---|
| `send_brief` | Sends the round's brief. `request_id = run_id:round`, so a retried job reuses the search. No user id, name or email. Before the run's first round: skip names (people the user turned down or already contacts, for Find more, everyone in the goal; otherwise only the turned down or contacted whose organization and site we do not know, since sourcing skips by name alone; at most 100) and the user's own work domain |
| `wait` | Polls sourcing until done; takes its people, plan, notes and usage. Sourcing's progress is kept in Redis (`meet-people:progress:{run_id}`, 2 hours) as it comes |
| `team_pages` | Up to 5 companies a round through `/v1/company-people`, skipping those whose team page sourcing already read (`team_page_read`). Staff whose title fits the plan's roles, by the same rule as sourcing's `role_fits`. Empty and failed pages are totalled over the run |
| `merge_and_gate` | Repeats merged; removed: turned down or already contacted (a namesake at a different known organization is someone else), on do_not_contact, a job title the user leaves out, more than 3 per org. People from an earlier search stay (stored once per goal). The people kept so far are saved for this run with no fit, so the user sees them early. Fewer than 5 and a wider round would search something new: another round. Never padded |
| `score` | AI 3, the user's model for `outreach_draft`, on the best 25 by code's checks. Up to 9 people take one call, 25 take three side by side, and whoever a finished call kept shows as checked while the others wait. A call that fails leaves only its own people to code's checks. Per person it checks role, field, place and, when the goal says why, subject: whether their own data relates to that reason (match, partial, unknown or no, with evidence from the person's own data). Code turns the checks into points: role 50/25/10/0, field and place 25/12/3/0, subject 30/15/8/0; a check the user gave nothing for is skipped and its points shared. Fit under 60 is removed, unless nobody reaches 60: then up to 5 people whose role is a match or partial and whose fit is 40 or more stay, at their real score, with a note. A GitHub developer with a repository of 100 or more stars counts as a role match when the user asked for maintainers or the repository is in the wanted area. Without the model, code makes the same checks. The same calls ask for common ground between the user's profile (no email or phone) and each person; code drops any pair it cannot find on both sides. `open_to_talk` is only ever a quote. People are ordered by the user's weights (below) |
| `find_emails` | Top 5, the user's own Apollo, Hunter or Prospeo (shared waterfall). 15 s each, 60 s in all, 2 at once. A 451 opt-out drops the person; the monthly cap stops it |
| `save` | People (with `fit_breakdown`), sources and the result in one transaction. This run's early rows that did not make it are deleted, unless the user already acts on them. Plain notes: one for team pages that gave nobody or could not be reached, and at most 3 for why people were left out |

## The order of people

`rank` (0 to 100, higher is better) is worked out from each person's stored
checks with the goal's weights, plus whether they are open to talk and whether
the user can help them; not knowing either costs a little. `PUT /choosing`
re-orders everyone saved at once, with no model call. Fit and the 60 line are
not affected by weights.

## No email, no draft

For meet people only, a person with no email, or one that bounced, gets no
draft (409 `person_has_no_email`, `outreach_meet.ensure_email`), checked before
any run or model call. `email_checked_at` records a lookup even when it found
nothing. A finder with no credit left answers 409 `provider_out_of_credit`.

## After the message

`services/conversations.py`: one meeting per person (plan, preparation,
summary, outcome) and a reply to what they wrote. The preparation uses only
saved facts and drops lines without one. Their message, the reply and the
summary are not saved or logged, and the notes go into no prompt about another
person. `services/introduction.py` writes the user's introduction and refuses
numbers and names their profile and goal do not hold. `services/connections.py`
groups shared ground and points from someone met to someone on the same event
page, with no model.

## Stopping

`POST /search/{run_id}/stop` with `{"keep": true|false}`. The request is kept
in the run's params and the job checks it before each step. Sourcing is told to
cancel. `keep` scores and saves who was found (none dropped for a low fit, no
email lookups, no wider round); `discard` removes what this run added, never
people from earlier searches or anyone already written to. A run no worker has
claimed ends at once.

While a run is active, a start with different words answers 409
`search_already_running` instead of returning the old run.

## Find more

`POST /search?find_more=true` goes on from the last finished search with the
same words: the round after its last round, with its plan (no planning
call). When no wider round is left it answers 409
`search_as_wide_as_it_gets`. With other words, a fresh search.

## When a search starts and how it ends

- Onboarding and `POST /api/goals` both start a meet people goal's first search, best effort. The web also starts one on a goal that was never searched.
- A run where every web search failed and no other source found anyone ends `failed` with `people_search_web_down`, never "we found 0 people".
- A person has no company. Drafting to them (`app/services/outreach_meet.py`) uses why they were picked and what their page says, and their drafts show in the review queue with no company fields.

## Where things live

| Folder | Holds |
|---|---|
| `jobs/find_people.py` | The arq job, on `run_pipeline_job` |
| `graph/` | One file per node, `build.py` wires them |
| `services/` | The sourcing client, team pages, checks, scoring, common ground, ranking, emails, progress, runs, conversations, introduction, connections |
| `schemas/` | What sourcing sends and what this service returns |
| `models/`, `db/` | `person_sources`, `meet_people_results`, `meetings`, `meet_people_preferences`, and the queries |

People are rows in `people` with no company (`company_id` null,
`role_category` `other`), deduplicated per goal on name and organization.
Job-seeker lists read only people with a company.

Routes: `journeys/meet_people/routes.py`, `/api/goals/{goal_id}/meet-people/search`
(3 a day per user, `find_more` optional), `/search/latest`, `/search/{run_id}`,
and `/people` (every person the goal's searches found: the newest search,
earlier searches grouped by their words and day, and people in progress).
`routes_conversations.py`: `/people/{person_id}/meeting` (with `/prep`,
`/summary`, `/outcome`) and `/reply`. `routes_goal.py`: `/connections`,
`/introduction`, `/choosing`.

A run left pending or running past `STALE_RUN_AFTER["meet_people_find"]`
is failed by the sweep, so it never blocks the goal's next search.

## What the screens read and change

- Not now: `people_records.ensure_outreach_open` refuses anything that writes, saves, sends or
  schedules for the person, and waiting sends are taken back.
- Just missed: the gates and the scoring collect who was dropped narrowly; five are stored on
  `meet_people_results.just_missed`.
- What Introlee knows (`services/knows.py`): built from the saved profile. The profile saves no
  origin for its own fields; only career stories marked `uploaded` count as read. Guesses are
  counted in `services/guesses.py` and their answers are in `user_settings.guess_answers`.
- Proposed texts (introduction change, message change, writing preview) are never saved.

## Tests

`tests/meet_people/`. Sourcing is faked with `httpx.MockTransport`; no test
uses the network.
