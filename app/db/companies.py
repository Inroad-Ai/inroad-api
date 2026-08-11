"""Supabase PostgREST access for the companies and research_runs tables.

The only layer allowed to touch Postgres. Calls Supabase's REST API over
httpx rather than a Supabase SDK, forwarding the caller's own bearer token
as-is so Postgres RLS (auth.uid() = user_id) does the scoping. Every
function here also adds its own user_id=eq.<id> filter on top of that: RLS
is the backstop, not the only line of defense, so a query run with a
service-role key by mistake would still be scoped correctly.
"""

from __future__ import annotations

from typing import Any, Optional

import httpx

from app.core.config import settings
from app.core.errors import AppError
from app.schemas.company import CompanySort

_SORT_TO_ORDER = {
    CompanySort.updated_desc: "updated_at.desc",
    CompanySort.updated_asc: "updated_at.asc",
    CompanySort.created_desc: "created_at.desc",
    CompanySort.created_asc: "created_at.asc",
    CompanySort.domain_asc: "domain.asc",
    CompanySort.domain_desc: "domain.desc",
}


def _headers(token: str, *, prefer: Optional[str] = None) -> dict[str, str]:
    headers = {
        "apikey": settings.supabase_anon_key,
        "Authorization": f"Bearer {token}",
    }
    if prefer:
        headers["Prefer"] = prefer
    return headers


async def _request(
    method: str,
    path: str,
    *,
    token: str,
    params: Optional[dict[str, str]] = None,
    json: Optional[dict[str, Any]] = None,
    headers: Optional[dict[str, str]] = None,
    error_code: str = "companies_fetch_failed",
    error_message: str = "Could not reach the database",
) -> httpx.Response:
    async with httpx.AsyncClient(timeout=settings.service_timeout) as client:
        try:
            return await client.request(
                method,
                f"{settings.supabase_url}{path}",
                params=params,
                json=json,
                headers=headers or _headers(token),
            )
        except httpx.HTTPError as exc:
            raise AppError(error_code, error_message, status_code=502) from exc


async def list_companies(
    *,
    token: str,
    user_id: str,
    search: Optional[str],
    stage: Optional[str],
    sort: CompanySort,
    page: int,
    page_size: int,
) -> tuple[list[dict[str, Any]], int]:
    """Returns (rows, total_count) for one page of the caller's companies."""
    offset = (page - 1) * page_size
    params: dict[str, str] = {
        "select": "*",
        "order": _SORT_TO_ORDER[sort],
        "user_id": f"eq.{user_id}",
    }
    if search:
        # ilike pattern; escape PostgREST's own operator syntax so a caller
        # typing "*" or "," searches for it literally, not as an operator.
        escaped = search.replace("\\", "\\\\").replace("*", r"\*").replace(",", r"\,")
        params["domain"] = f"ilike.*{escaped}*"
    if stage:
        params["stage"] = f"eq.{stage}"

    headers = _headers(token, prefer="count=exact")
    headers["Range-Unit"] = "items"
    headers["Range"] = f"{offset}-{offset + page_size - 1}"

    response = await _request(
        "GET", "/rest/v1/companies", token=token, params=params, headers=headers
    )

    # PostgREST answers a page requested past the end of the result set with
    # 416 Range Not Satisfiable rather than an empty 200. That's a normal
    # outcome here (the caller's own total shrank, or they're on a stale
    # page), not a failure - report it as an empty page, not an error.
    if response.status_code == 416:
        return [], _parse_total(response.headers.get("content-range"), fallback=0)

    if response.status_code >= 400:
        raise AppError(
            "companies_fetch_failed",
            "Could not load companies",
            status_code=502,
            details={"supabase_status": response.status_code},
        )

    rows = response.json()
    return rows, _parse_total(response.headers.get("content-range"), fallback=len(rows))


async def get_company(
    *, token: str, user_id: str, company_id: str
) -> Optional[dict[str, Any]]:
    """A single company row, or None if it doesn't exist or isn't the
    caller's - the two are indistinguishable on purpose, so a guessed id
    never confirms another user's data exists."""
    params = {
        "select": "*",
        "id": f"eq.{company_id}",
        "user_id": f"eq.{user_id}",
        "limit": "1",
    }
    response = await _request("GET", "/rest/v1/companies", token=token, params=params)
    if response.status_code >= 400:
        raise AppError(
            "companies_fetch_failed",
            "Could not load company",
            status_code=502,
            details={"supabase_status": response.status_code},
        )
    rows = response.json()
    return rows[0] if rows else None


async def upsert_company(
    *, token: str, user_id: str, domain: str, fields: dict[str, Any]
) -> dict[str, Any]:
    """Insert a company row, or update the current-state fields on an
    existing one for this (user_id, domain). `fields` deliberately excludes
    stage/contacted_at/notes: those are pipeline-management state a research
    run must never touch, so PostgREST's merge-duplicates upsert only
    overwrites what's actually present in the payload."""
    payload = {"user_id": user_id, "domain": domain, **fields}
    params = {"on_conflict": "user_id,domain"}
    headers = _headers(
        token, prefer="resolution=merge-duplicates,return=representation"
    )
    response = await _request(
        "POST",
        "/rest/v1/companies",
        token=token,
        params=params,
        json=payload,
        headers=headers,
        error_code="company_save_failed",
        error_message="Could not save company",
    )
    if response.status_code >= 400:
        raise AppError(
            "company_save_failed",
            "Could not save company",
            status_code=502,
            details={"supabase_status": response.status_code},
        )
    rows = response.json()
    if not rows:
        raise AppError("company_save_failed", "Save did not return a row", status_code=502)
    return rows[0]


async def update_company(
    *, token: str, user_id: str, company_id: str, fields: dict[str, Any]
) -> Optional[dict[str, Any]]:
    """PATCHes the given fields on one company row. Returns None if the row
    doesn't exist or isn't the caller's, rather than raising, so callers can
    turn that into a 404 with their own message."""
    params = {"id": f"eq.{company_id}", "user_id": f"eq.{user_id}"}
    headers = _headers(token, prefer="return=representation")
    response = await _request(
        "PATCH",
        "/rest/v1/companies",
        token=token,
        params=params,
        json=fields,
        headers=headers,
        error_code="company_update_failed",
        error_message="Could not update company",
    )
    if response.status_code >= 400:
        raise AppError(
            "company_update_failed",
            "Could not update company",
            status_code=502,
            details={"supabase_status": response.status_code},
        )
    rows = response.json()
    return rows[0] if rows else None


async def insert_research_run(
    *,
    token: str,
    user_id: str,
    company_id: str,
    raw_response: dict[str, Any],
    partial: bool,
    from_cache: bool,
    elapsed_ms: int,
) -> dict[str, Any]:
    payload = {
        "user_id": user_id,
        "company_id": company_id,
        "raw_response": raw_response,
        "partial": partial,
        "from_cache": from_cache,
        "elapsed_ms": elapsed_ms,
    }
    headers = _headers(token, prefer="return=representation")
    response = await _request(
        "POST",
        "/rest/v1/research_runs",
        token=token,
        json=payload,
        headers=headers,
        error_code="research_run_save_failed",
        error_message="Could not save research run",
    )
    if response.status_code >= 400:
        raise AppError(
            "research_run_save_failed",
            "Could not save research run",
            status_code=502,
            details={"supabase_status": response.status_code},
        )
    rows = response.json()
    if not rows:
        raise AppError(
            "research_run_save_failed", "Save did not return a row", status_code=502
        )
    return rows[0]


async def list_research_runs(
    *, token: str, user_id: str, company_id: str, limit: int
) -> tuple[list[dict[str, Any]], int]:
    """Newest-first research_runs rows for one company, capped at `limit`,
    plus the total count - one request covers both the "latest research"
    section (recent_runs[0]) and the run-history count."""
    params = {
        "select": "*",
        "company_id": f"eq.{company_id}",
        "user_id": f"eq.{user_id}",
        "order": "created_at.desc",
    }
    headers = _headers(token, prefer="count=exact")
    headers["Range-Unit"] = "items"
    headers["Range"] = f"0-{max(limit - 1, 0)}"

    response = await _request(
        "GET", "/rest/v1/research_runs", token=token, params=params, headers=headers
    )
    if response.status_code == 416:
        return [], _parse_total(response.headers.get("content-range"), fallback=0)
    if response.status_code >= 400:
        raise AppError(
            "research_runs_fetch_failed",
            "Could not load research history",
            status_code=502,
            details={"supabase_status": response.status_code},
        )
    rows = response.json()
    return rows, _parse_total(response.headers.get("content-range"), fallback=len(rows))


async def list_companies_for_overview(
    *, token: str, user_id: str
) -> list[dict[str, Any]]:
    """stage + contacted_at + created_at for every one of the caller's
    companies, in one round trip - the service layer aggregates these in
    memory rather than issuing a separate count query per stage/week."""
    params = {"select": "stage,contacted_at,created_at", "user_id": f"eq.{user_id}"}
    response = await _request("GET", "/rest/v1/companies", token=token, params=params)
    if response.status_code >= 400:
        raise AppError(
            "companies_fetch_failed",
            "Could not load overview stats",
            status_code=502,
            details={"supabase_status": response.status_code},
        )
    return response.json()


def _parse_total(content_range: Optional[str], *, fallback: int) -> int:
    # Shape is "{start}-{end}/{total}", or "*/0" when the result is empty.
    if not content_range or "/" not in content_range:
        return fallback
    _, _, total = content_range.rpartition("/")
    return int(total) if total.isdigit() else fallback
