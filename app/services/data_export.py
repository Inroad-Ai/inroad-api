"""Everything a person keeps in IntroLee, as one document they can download.

The tables are named one by one, so a new one is never handed out by accident:
add it here when it holds something a person would expect to take with them.
Passwords, sign-in tokens and connected-account keys are never included."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from fastapi.encoders import jsonable_encoder
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    billing,
    company,
    contact_ledger,
    do_not_contact,
    enrichment_usage,
    goal,
    llm_assignment,
    match_rating,
    notification,
    onboarding_draft,
    outreach_draft,
    outreach_edit,
    outreach_send_log,
    person,
    person_outcome,
    pipeline_run,
    profile,
    saved_item,
    today_item_state,
    user,
    user_settings,
)
from app.models.connection import Connection
from app.pipelines.founder_customers.models import (
    founder_check_set,
    founder_contact,
    founder_deal,
    founder_product,
    founder_reminder,
    founder_result,
    founder_scheduled_reply,
    founder_search_setting,
    founder_sent_reply,
    founder_writing,
)
from app.pipelines.industry_explore.models.industry_request import IndustryRequest
from app.pipelines.meet_people.models import meet_people

_OWNED: tuple[type[Any], ...] = (
    profile.Profile,
    user_settings.UserSettings,
    goal.Goal,
    company.Company,
    person.Person,
    person_outcome.PersonOutcome,
    saved_item.SavedItem,
    do_not_contact.DoNotContact,
    contact_ledger.ContactLedger,
    outreach_draft.OutreachDraft,
    outreach_edit.OutreachEdit,
    outreach_send_log.OutreachSendLog,
    notification.Notification,
    match_rating.MatchRating,
    today_item_state.TodayItemState,
    pipeline_run.PipelineRun,
    onboarding_draft.OnboardingDraft,
    llm_assignment.LLMAssignment,
    enrichment_usage.EnrichmentUsage,
    billing.CreditLot,
    billing.CreditCharge,
    billing.Subscription,
    founder_product.FounderProduct,
    founder_search_setting.FounderSearchSetting,
    founder_search_setting.FounderAlert,
    founder_check_set.FounderCheckSet,
    founder_contact.FounderContact,
    founder_deal.FounderDeal,
    founder_reminder.FounderReminder,
    founder_reminder.FounderNoticeState,
    founder_reminder.FounderSentEmail,
    founder_result.FounderResult,
    founder_sent_reply.FounderSentReply,
    founder_scheduled_reply.FounderScheduledReply,
    founder_writing.FounderWriting,
    meet_people.MeetPeoplePreferences,
    meet_people.MeetPeopleResult,
    meet_people.MeetAnswer,
    meet_people.Meeting,
    IndustryRequest,
)


async def export_for(db: AsyncSession, *, user_id: UUID) -> dict[str, Any]:
    account = await db.get(user.User, user_id)
    data: dict[str, list[dict[str, Any]]] = {}
    for model in _OWNED:
        rows = await db.scalars(select(model).where(model.user_id == user_id))
        data[model.__tablename__] = [_plain(row) for row in rows]

    sources = await db.scalars(
        select(meet_people.PersonSource)
        .join(person.Person, person.Person.id == meet_people.PersonSource.person_id)
        .where(person.Person.user_id == user_id)
    )
    data[meet_people.PersonSource.__tablename__] = [_plain(row) for row in sources]

    # The services someone connected, never the keys that open them.
    connections = await db.scalars(select(Connection).where(Connection.user_id == user_id))
    data[Connection.__tablename__] = [
        jsonable_encoder({"provider": c.provider, "status": c.status, "connected": c.created_at})
        for c in connections
    ]

    return {
        "exported_at": datetime.now(UTC).isoformat(),
        "account": jsonable_encoder(
            {"email": account.email, "created": account.created_at} if account else {}
        ),
        "data": {table: rows for table, rows in data.items() if rows},
    }


def _plain(row: Any) -> dict[str, Any]:
    return jsonable_encoder(
        {c.key: getattr(row, c.key) for c in row.__mapper__.column_attrs if c.key != "user_id"}
    )
