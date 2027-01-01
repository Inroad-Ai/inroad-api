# Contributing to IntroLee API

Thanks for helping out. This guide explains how to get a change from your
machine into production. It is short on purpose, so please read all of it once.

## The branch flow

We use two long-lived branches:

| Branch    | Purpose                                                 |
| --------- | ------------------------------------------------------- |
| `staging` | Where all work lands first. This is the default branch. |
| `main`    | Production. It only receives merges from `staging`.     |

The rules:

1. Every branch you create starts from `staging`.
2. Every pull request you open targets `staging`.
3. Nobody pushes directly to `main` or `staging`. Use a pull request.
4. A pull request needs **one approval** before it is merged.
5. `main` is updated by a release pull request from `staging` into `main`.
   Only a maintainer opens and merges that one.
6. CI runs on every pull request and on every push to `staging` and `main`. It
   must pass before merging.

CI also rejects any pull request into `main` that does not come from `staging`.

## Getting set up

You need Python 3.11 or newer and [uv](https://docs.astral.sh/uv/). The app also
needs Postgres and Redis running. The README explains how to start them.

```bash
git clone https://github.com/IntroLee-Ai/introlee-api.git
cd introlee-api
git checkout staging
uv sync
cp .env.example .env     # fill in DATABASE_URL, JWT_SECRET and FERNET_KEY
uv run alembic upgrade head
uv run uvicorn app.main:app --reload --port 8000
```

## Git hooks

Install the hooks once after cloning. You need [pre-commit](https://pre-commit.com),
which you can get with `uv tool install pre-commit`.

```bash
pre-commit install
```

That one command installs all three hooks:

| Hook         | When it runs | What it does                                                   |
| ------------ | ------------ | -------------------------------------------------------------- |
| `pre-commit` | `git commit` | Malware scan, then `ruff check --fix` and `ruff format` on staged files |
| `commit-msg` | `git commit` | Rejects em dashes, `Co-Authored-By` lines and AI tool mentions |
| `pre-push`   | `git push`   | Malware scan and `ruff check .` on the whole repo              |

If a hook fails, read the message, fix the problem and commit again. Skipping
hooks with `--no-verify` is not allowed. CI runs the same checks and will fail
the pull request anyway.

## Making a change

1. Update your local `staging`:

   ```bash
   git checkout staging
   git pull origin staging
   ```

2. Create a branch from it. Use a short name with one of these prefixes:

   | Prefix      | Use it for                                  |
   | ----------- | ------------------------------------------- |
   | `feat/`     | A new feature                               |
   | `fix/`      | A bug fix                                   |
   | `refactor/` | A change that does not alter behavior       |
   | `chore/`    | Tooling, dependencies, config               |
   | `docs/`     | Documentation only                          |

   ```bash
   git checkout -b feat/short-description
   ```

3. Make your change. Keep it focused. One pull request should do one thing.

4. Check your work before pushing:

   ```bash
   uv run ruff check .
   uv run ruff format --check .
   uv run pytest
   ```

5. If you change a database table, add a new migration file in
   `alembic/versions/`. Never change the database by hand.

6. Commit with a clear message that says what changed and why. Present tense,
   short first line, for example `Add retry for failed research jobs`.

7. Push and open a pull request into `staging`:

   ```bash
   git push -u origin feat/short-description
   ```

## Sign your commits (DCO)

Every commit must carry a `Signed-off-by` line, which says you wrote the change
or have the right to submit it under this repo's license
([developercertificate.org](https://developercertificate.org)):

```bash
git commit -s -m "Add retry for failed research jobs"
```

## Pull requests

- Fill in the pull request template. Explain what changed and why.
- Link the issue or task if there is one.
- Keep the diff small enough to review in one sitting. Split large work.
- Make sure the base branch is `staging`.
- Reply to review comments and push fixes to the same branch. Do not open a new
  pull request.
- Once you have one approval and CI is green, the change can be merged.

## Code guidelines

- Follow the conventions in the README and in `CLAUDE.md`.
- Ruff decides formatting and lint rules. Do not argue with it in review.
- Do not leave `print()` statements behind.
- If a router or schema changes, check that `/openapi.json` still reflects
  reality. The frontend generates its typed client from it.
- Add or update tests for the behavior you change.

## Security

- Never commit `.env` files, keys, tokens or passwords. CI scans for secrets and
  will block the pull request.
- Report vulnerabilities privately. Do not open a public issue. See
  [`SECURITY.md`](SECURITY.md).

## Reporting bugs and asking for features

Use the issue templates under the Issues tab. Include the steps to reproduce a
bug, what you expected, and what happened instead.
