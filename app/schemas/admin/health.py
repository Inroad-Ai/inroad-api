from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel


class AdminHealthSample(BaseModel):
    checked_at: datetime
    service: str
    status: Literal["ok", "degraded", "down"]
    latency_ms: int | None
    details: dict


class AdminHealthHistory(BaseModel):
    service: str
    range: Literal["24h", "7d", "30d"]
    items: list[AdminHealthSample]


class AdminQueueStatus(BaseModel):
    queue: str
    depth: int
    worker_healthy: bool
    health_check: str | None = None
