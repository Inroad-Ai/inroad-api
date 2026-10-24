# Security Policy

This repo is private and invite-only, part of the `Inroad-Ai` org along with
`inroad-web`, `inroad-sourcing`, `inroad-docs` and the reserved
`inroad-intelligence`. This file covers all of them; you don't need a
separate copy in each one to know where to report something.

## Reporting a vulnerability

If you find a security issue in any of these repos (a broken
authorization check, a leaked secret, a way to read another user's data, a
dependency with a known CVE that's actually reachable), report it directly
to abdulmoiz3140@gmail.com. Don't open a public GitHub issue for it.

Include what you found, how to reproduce it, and what you think the impact
is. You'll get an acknowledgment within 2 business days and a fix or
mitigation plan within 7, depending on severity.

## Scope

In scope: `inroad-api`, `inroad-web`, `inroad-sourcing`, `inroad-docs`, and
any infrastructure they depend on directly (Postgres, Redis, the Gmail OAuth
integration, the Apollo/Hunter connections, Olostep, the service-token
boundary between `inroad-api` and `inroad-sourcing`). Third-party services
themselves (Gmail, Apollo, Hunter, Olostep, the LLM providers) are out of
scope, report those to the vendor.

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
  `inroad-api` holds.
- Service boundary: `inroad-sourcing` must never receive user data (no
  `user_id`, resume, profile text, saved companies or Apollo/Hunter
  results), and must refuse any request without a verified service token.
  A path that leaks either way is high severity.
- Resume/file handling: uploaded files are processed in memory and never
  persisted to storage. A path that writes a raw upload to disk or object
  storage is a regression, not a feature.
