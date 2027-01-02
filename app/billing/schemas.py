from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.billing.plans import Action, Item


class ActionPrice(BaseModel):
    action: Action
    credits: int
    # Free uses a month without Pro, and how many of them are gone.
    free_limit: int
    free_used: int
    # This person cannot do it at all without Pro, whatever credits they have.
    needs_pro: bool


class CreditLotOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    source: str
    remaining: int
    expires_at: datetime


class OfferOut(BaseModel):
    item: Item
    price_cents: int
    credits: int


class ChargeOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    action: str
    free: bool
    credits: int
    created_at: datetime
    returned_at: datetime | None


class BillingOut(BaseModel):
    # False hides everything about plans and credits.
    enabled: bool
    pro: bool = False
    # A payment failed and Polar is trying the card again.
    payment_failed: bool = False
    cancels_at_period_end: bool = False
    period_ends_at: datetime | None = None
    balance: int = 0
    # Nothing starts by itself for this person until they have Pro or credits.
    automatic_work_paused: bool = False
    free_resets_at: datetime | None = None
    pack_valid_days: int = 0
    lots: list[CreditLotOut] = []
    actions: list[ActionPrice] = []
    offers: list[OfferOut] = []
    recent: list[ChargeOut] = []


class CheckoutIn(BaseModel):
    item: Item


class RedirectOut(BaseModel):
    url: str
