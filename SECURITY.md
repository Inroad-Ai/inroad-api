# Security Policy

This policy covers every repo in the `IntroLee-Ai` org: `introlee-api`,
`introlee-web`, `introlee-sourcing`, `introlee-intelligence`, `introlee-agents`, `introlee-docs` and
`introlee-admin`. The other repos point here instead of keeping their own copy.

## Reporting a vulnerability

Report it privately through GitHub: open the affected repo's **Security** tab
and click **Report a vulnerability** (for this repo,
<https://github.com/IntroLee-Ai/introlee-api/security/advisories/new>). Only the
maintainers can see the report. Don't open a public issue, pull request or
discussion for it.

Include what you found, how to reproduce it, and what you think the impact
is. You'll get an acknowledgment within 2 business days and a fix or
mitigation plan within 7, depending on severity. Once a fix ships, the
advisory is published and you're credited unless you ask not to be.

## Supported versions

Only the latest commit on the default branch (`staging`, or `main` where a
repo has no `staging`) gets security fixes. There are no maintained release
lines yet.

## Scope

In scope: all six repos above and the boundaries between them (the Ed25519
service tokens `introlee-api` uses to call `introlee-sourcing` and
`introlee-intelligence`), plus how the code uses Postgres, Redis, Gmail OAuth,
the Apollo and Hunter connections, Olostep and the LLM providers.
Third-party services themselves (Gmail, Apollo, Hunter, Olostep, the LLM
providers) are out of scope; report those to the vendor.

## What matters most here

- Authorization: every query against a user-data table must filter by
  `user_id`. There's no database-level Row Level Security backstop, the
  application code is the only enforcement point. A missing filter is the
  highest-severity class of bug in this codebase.
- Secrets: the JWT signing secret and the Fernet encryption key are
  independent by design. A report showing one can be derived from the
  other, or that either is exposed anywhere (logs, error responses, a
  committed `.env`), is treated as critical regardless of how it was found.
  The same goes for the Ed25519 service-token private key
  (`INROAD_SERVICE_TOKEN_PRIVATE_KEY`), a third independent secret that only
  `introlee-api` holds.
- Service boundary: `introlee-sourcing` must never receive user data (no
  `user_id`, resume, profile text, saved companies or Apollo/Hunter
  results), and `introlee-intelligence` receives only an opted-in user's
  profile snapshot. Both must refuse any request without a verified service
  token. A path that leaks either way is high severity.
- Resume/file handling: uploaded files are processed in memory and never
  persisted to storage. A path that writes a raw upload to disk or object
  storage is a regression, not a feature.
