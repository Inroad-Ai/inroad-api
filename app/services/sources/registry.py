"""Every source the orchestrator knows about, in the order it prefers them.

Adding a platform is a module plus a line here; nothing in the orchestrator
names a source directly.
"""

from __future__ import annotations

from typing import Optional

from app.services.sources import ashby, careers_page, greenhouse, lever
from app.services.sources.base import JobSource

ATS_SOURCES: tuple[JobSource, ...] = (
    greenhouse.source,
    lever.source,
    ashby.source,
)

CAREERS_PAGE = careers_page.source


def ats_source_by_name(name: str) -> Optional[JobSource]:
    return next((s for s in ATS_SOURCES if s.name == name), None)
