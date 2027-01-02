"""AI usage: who is set to which model, whose key pays, and what agent calls
cost. Prompts, outputs and keys are never read here.

Costs come from inroad-agents, which prices each call when it is recorded.
A call with no price is counted as unpriced, never as free.
"""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from app.admin_panel import db as panel_db
from app.admin_panel import peers
from app.admin_panel.access import window
from app.admin_panel.schemas import AiUsageResponse, CountItem, UsageRow, Window

# Bump when inroad-agents changes how it prices calls.
PRICING_VERSION = "agents-recorded-cost-v1"


async def read(db: AsyncSession, days: int) -> AiUsageResponse:
    start, end = window(days)
    assignments = [
        CountItem(
            key=f"{purpose}:{provider}:{model}",
            label=f"{purpose} -> {provider} {model}",
            value=int(n),
        )
        for purpose, provider, model, n in await panel_db.assignment_counts(db)
    ]
    user_keys = await panel_db.key_accounts(db)
    total = await panel_db.total_users(db)
    params = {"group_by": "model", "since": start.isoformat(), "until": end.isoformat()}
    body, state = await peers.call(
        "inroad-agents", "GET", "/v1/observability/usage", params=params, scope="observability:read"
    )
    rows: list[UsageRow] = []
    unpriced = 0
    cost_total = 0.0
    priced_any = False
    for item in (body or {}).get("rows", []):
        key = str(item.get("key") or "unknown:unknown")
        provider, _, model = key.partition(":")
        cost = item.get("cost_usd")
        calls = int(item.get("calls") or 0)
        if cost is None:
            unpriced += calls
        else:
            priced_any = True
            cost_total += float(cost)
        rows.append(
            UsageRow(
                provider=provider or "unknown",
                model=model or "unknown",
                purpose="agents",
                key_source="platform",
                calls=calls,
                failed=int(item.get("failed_calls") or 0),
                input_tokens=int(item.get("input_tokens") or 0),
                output_tokens=int(item.get("output_tokens") or 0),
                p50_latency_ms=int(item["avg_latency_ms"]) if item.get("avg_latency_ms") else None,
                cost_usd=float(cost) if cost is not None else None,
                priced=cost is not None,
            )
        )
    return AiUsageResponse(
        window=Window(days=days, start=start, end=end),
        pricing_version=PRICING_VERSION,
        assignments=assignments,
        user_key_accounts=user_keys,
        platform_key_accounts=max(total - user_keys, 0),
        agent_usage=rows,
        total_cost_usd=round(cost_total, 4) if priced_any else None,
        unpriced_calls=unpriced,
        platform_share=round(100 * (total - user_keys) / total, 1) if total else None,
        peer=state,
    )
