"""Every source the orchestrator knows about, in the order it prefers them.

Adding a platform is a module plus a line here; nothing in the orchestrator
names a source directly.
"""

from __future__ import annotations

from typing import Optional

from app.services.sources import ashby, careers_page, greenhouse, lever
from app.services.sources.base import JobSource, SourceCapabilities

ATS_SOURCES: tuple[JobSource, ...] = (
    greenhouse.source,
    lever.source,
    ashby.source,
)

CAREERS_PAGE = careers_page.source


def ats_source_by_name(name: str) -> Optional[JobSource]:
    return next((s for s in ATS_SOURCES if s.name == name), None)


def capabilities_for_source(name: Optional[str]) -> Optional[SourceCapabilities]:
    """Capabilities by source name, for callers holding a result rather than
    the source that produced it."""
    if name is None:
        return None
    for source in (*ATS_SOURCES, CAREERS_PAGE):
        if source.name == name:
            return source.capabilities
    return None
