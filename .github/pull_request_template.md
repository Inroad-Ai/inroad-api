## Target branch

- [ ] This pull request targets `staging` (all normal work)
- [ ] This is a release pull request from `staging` into `main` (maintainers only)

## What & Why

<!-- What changed and why? -->

## Related Issue / Task

<!-- Example: Closes #123 -->

## Changes

<!-- List the important changes made in this PR. -->

- 
- 
- 

## How was this implemented?

<!--
Briefly explain the important technical decisions.
Mention any new service, module, API, database model, external service,
or significant change to the existing flow.
-->


## Checklist

- [ ] `ruff check . && ruff format --check . && pytest` all pass
- [ ] Any table change is a new file in `alembic/versions/`, not a manual DB change
- [ ] No `.env`, secret, or credential staged
- [ ] No leftover `print()` statements
- [ ] `/openapi.json` still reflects reality if a router or schema changed (frontend's typed client is generated from it)
- [ ] `introlee-docs` architecture docs and `docs/decisions/` updated if this makes an architectural decision (new table, new API shape, a new library, a decision reversal)

## Notes

<!-- Anything important for reviewers. -->
