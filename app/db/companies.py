"""Supabase PostgREST access for the companies table.

The only layer allowed to touch Postgres. Calls Supabase's REST API over
httpx rather than a Supabase SDK, forwarding the caller's own bearer token
as-is - Postgres RLS (auth.uid() = user_id) does the scoping, so this layer
never adds its own user_id filter.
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


async def list_companies(
    *,
    token: str,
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
    }
    if search:
        # ilike pattern; escape PostgREST's own operator syntax so a caller
        # typing "*" or "," searches for it literally, not as an operator.
        escaped = search.replace("\\", "\\\\").replace("*", r"\*").replace(",", r"\,")
        params["domain"] = f"ilike.*{escaped}*"
    if stage:
        params["stage"] = f"eq.{stage}"

    headers = {
        "apikey": settings.supabase_anon_key,
        "Authorization": f"Bearer {token}",
        "Range-Unit": "items",
        "Range": f"{offset}-{offset + page_size - 1}",
        "Prefer": "count=exact",
    }

    async with httpx.AsyncClient(timeout=settings.service_timeout) as client:
        try:
            response = await client.get(
                f"{settings.supabase_url}/rest/v1/companies",
                params=params,
                headers=headers,
            )
        except httpx.HTTPError as exc:
            raise AppError(
                "companies_fetch_failed",
                "Could not reach the database",
                status_code=502,
            ) from exc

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


def _parse_total(content_range: Optional[str], *, fallback: int) -> int:
    # Shape is "{start}-{end}/{total}", or "*/0" when the result is empty.
    if not content_range or "/" not in content_range:
        return fallback
    _, _, total = content_range.rpartition("/")
    return int(total) if total.isdigit() else fallback
