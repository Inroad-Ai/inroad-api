"""Shared fixtures.

The cache and history are process-wide singletons, which is fine in a server
and poison in a test suite: without this reset, the second test to research
"acme.com" would silently get the first test's cached dossier back and assert
against stale data.
"""

from __future__ import annotations

import pytest

from app.db.cache import cache
from app.db.history import history


@pytest.fixture(autouse=True)
def reset_state():
    """Give every test an empty cache and history, before and after."""
    cache.clear()
    history.clear()
    yield
    cache.clear()
    history.clear()
