"""The shared result shape every enrichment connector's lookup returns, so
services/connectors/enrichment.py can treat Apollo, Hunter, and whatever
comes next identically."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class ContactMatch:
    email: str | None
    linkedin_url: str | None
