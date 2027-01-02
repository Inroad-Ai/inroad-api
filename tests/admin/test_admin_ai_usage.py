from datetime import UTC, datetime
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.admin_panel import ai_usage
from app.admin_panel.schemas import PeerState


@pytest.fixture
def usage_db(monkeypatch):
    monkeypatch.setattr(ai_usage.panel_db, "assignment_counts", AsyncMock(return_value=[]))
    monkeypatch.setattr(ai_usage.panel_db, "key_accounts", AsyncMock(return_value=1))
    monkeypatch.setattr(ai_usage.panel_db, "total_users", AsyncMock(return_value=3))
    return SimpleNamespace()


@pytest.mark.asyncio
async def test_unavailable_usage_is_unknown_instead_of_free(usage_db, monkeypatch):
    state = PeerState(service="inroad-agents", state="unavailable", checked_at=datetime.now(UTC))
    monkeypatch.setattr(ai_usage.peers, "call", AsyncMock(return_value=(None, state)))
    result = await ai_usage.read(usage_db, 7)
    assert result.peer.state == "unavailable"
    assert result.total_cost_usd is None
    assert result.agent_usage == []


@pytest.mark.asyncio
async def test_usage_preserves_unpriced_calls_and_known_totals(usage_db, monkeypatch):
    rows = [
        {"key": "test:model-a", "calls": 2, "cost_usd": 0.25, "input_tokens": 100},
        {"key": "test:model-b", "calls": 3, "cost_usd": None, "input_tokens": 200},
    ]
    state = PeerState(service="inroad-agents", state="ok", checked_at=datetime.now(UTC))
    monkeypatch.setattr(ai_usage.peers, "call", AsyncMock(return_value=({"rows": rows}, state)))
    result = await ai_usage.read(usage_db, 30)
    assert result.total_cost_usd == 0.25
    assert result.unpriced_calls == 3
    assert result.agent_usage[1].cost_usd is None
    assert result.agent_usage[1].priced is False
    assert result.user_key_accounts == 1
    assert result.platform_key_accounts == 2
