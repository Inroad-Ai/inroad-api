"""What Free, Pro and the credit packs include. Every number comes from settings."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from app.core.settings import settings

Action = Literal[
    "draft", "company_research", "job_search", "customer_search", "people_search", "ask_file"
]
Item = Literal["pro", "pack_small", "pack_large"]

ACTIONS: tuple[Action, ...] = (
    "draft",
    "company_research",
    "job_search",
    "customer_search",
    "people_search",
    "ask_file",
)
# A run kind that is not here costs nothing.
RUN_ACTIONS: dict[str, Action] = {
    "outreach_draft": "draft",
    "company_match": "job_search",
    "founder_customers": "customer_search",
    "meet_people_find": "people_search",
}
# A search agents plans itself, from a request in Ask, opens no run of its own here.
SEARCH_ACTIONS: dict[str, Action] = {
    "job_seeker": "job_search",
    "founder": "customer_search",
    "meet_people": "people_search",
}


@dataclass(frozen=True)
class Offer:
    item: Item
    product_id: str
    price_cents: int
    credits: int


def cost(action: Action) -> int:
    return {
        "draft": settings.credits_draft,
        "company_research": settings.credits_company_research,
        "job_search": settings.credits_job_search,
        "customer_search": settings.credits_customer_search,
        "people_search": settings.credits_people_search,
        "ask_file": settings.credits_ask_file,
    }[action]


def free_runs(action: Action) -> int:
    return {
        "draft": settings.free_drafts,
        "company_research": settings.free_company_research,
        "job_search": settings.free_job_searches,
        "customer_search": settings.free_customer_searches,
        "people_search": settings.free_people_searches,
        "ask_file": settings.free_ask_files,
    }[action]


def offers() -> dict[Item, Offer]:
    return {
        "pro": Offer(
            "pro",
            settings.polar_product_pro,
            settings.pro_price_cents,
            settings.pro_monthly_credits,
        ),
        "pack_small": Offer(
            "pack_small",
            settings.polar_product_pack_small,
            settings.pack_small_price_cents,
            settings.pack_small_credits,
        ),
        "pack_large": Offer(
            "pack_large",
            settings.polar_product_pack_large,
            settings.pack_large_price_cents,
            settings.pack_large_credits,
        ),
    }
