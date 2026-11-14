from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from app.core.career_arc_limits import (
    DETAIL_MAX,
    HOW_IT_SHOWS_MAX,
    INTRO_MAX,
    LINK_MAX,
    LONG_FIELD_MAX,
    LOOKING_FOR_MAX,
    MAX_EVIDENCE,
    MAX_LINKS,
    MAX_PRINCIPLES,
    MAX_RECOGNITION,
    MAX_ROLES,
    MAX_SKILLS,
    MAX_STACK,
    MAX_STORIES_PER_ROLE,
    MAX_STORIES_TOTAL,
    MAX_STORY_SKILLS,
    MAX_STRENGTHS,
    MAX_TEAM_SIZE,
    MAX_THEMES,
    NOT_LOOKING_FOR_MAX,
    OVERVIEW_MAX,
    RECOGNITION_FIELD_MAX,
    ROLE_DETAIL_FIELDS,
    ROLE_SHORT_FIELDS,
    SCHEMA_VERSION,
    SHORT_FIELD_MAX,
    SKILL_MAX,
    STATEMENT_MAX,
    STORY_TEXT_FIELDS,
    STRENGTH_SKILL_MAX,
    TITLE_MAX,
    WORKING_STYLE_KEYS,
    WORKING_STYLE_MAX,
)
from app.schemas.pipeline import PipelineRunOut

RoleKind = Literal[
    "job",
    "project",
    "open_source",
    "education",
    "organization",
    "volunteering",
    "giving",
    "other",
]
ProjectStatus = Literal["live", "shipped", "in_progress", "paused", "retired"]
Ownership = Literal["solo", "led", "contributed"]
RecognitionKind = Literal["award", "ranking", "certification", "talk", "writing", "other"]


class StoryContent(BaseModel):
    """What the model fills in for one piece of work. No length limits here: a
    long field is trimmed afterwards with a warning, so it never fails the
    model call."""

    title: str = Field(min_length=1)
    situation: str | None = None
    my_role: str | None = None
    actions: str | None = None
    why: str | None = None
    trade_offs: str | None = None
    outcome: str | None = None
    limits: str | None = None
    lessons: str | None = None
    notes: str | None = None
    skills: list[str] = Field(default_factory=list)
    links: list[str] = Field(default_factory=list)


class RoleContent(BaseModel):
    organization: str | None = None
    role: str | None = None
    kind: RoleKind = "job"
    # Free text, like the resume parse: "Mar 2022", "Summer 2021", "2019-22".
    start_date: str | None = None
    end_date: str | None = None
    is_current: bool = False
    overview: str | None = None
    stack: list[str] = Field(default_factory=list)
    links: list[str] = Field(default_factory=list)
    # Projects.
    status: ProjectStatus | None = None
    ownership: Ownership | None = None
    team_size: int | None = None
    audience: str | None = None
    # Organizations, volunteering and giving.
    cause: str | None = None
    commitment: str | None = None
    reach: str | None = None
    stories: list[StoryContent] = Field(default_factory=list)


class StrengthContent(BaseModel):
    """A soft skill the model noticed, with the titles of the stories it rests
    on. Only ever a suggestion: the user accepts or dismisses it."""

    skill: str = Field(min_length=1)
    how_it_shows: str | None = None
    evidence_titles: list[str] = Field(default_factory=list)


class RecognitionContent(BaseModel):
    title: str = Field(min_length=1)
    issuer: str | None = None
    year: str | None = None
    link: str | None = None
    kind: RecognitionKind = "other"


class WorkingStyle(BaseModel):
    feedback: str | None = None
    communication: str | None = None
    decisions: str | None = None
    energizes: str | None = None
    drains: str | None = None


class CareerArcExtraction(BaseModel):
    """One section of a document, as the model reads it."""

    story: str | None = None
    looking_for: str | None = None
    themes: list[str] = Field(default_factory=list)
    principles: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    not_looking_for: str | None = None
    working_style: WorkingStyle = Field(default_factory=WorkingStyle)
    recognition: list[RecognitionContent] = Field(default_factory=list)
    strengths: list[StrengthContent] = Field(default_factory=list)
    roles: list[RoleContent] = Field(default_factory=list)


class CareerArcStory(StoryContent):
    id: uuid.UUID
    source: Literal["uploaded", "edited", "drafted"]
    featured: bool = False
    use_in_outreach: bool = True

    @model_validator(mode="after")
    def _within_limits(self) -> CareerArcStory:
        _check_length("title", self.title, TITLE_MAX)
        for name in STORY_TEXT_FIELDS:
            _check_length(name, getattr(self, name), LONG_FIELD_MAX)
        _check_items("skills", self.skills, MAX_STORY_SKILLS, SKILL_MAX)
        _check_items("links", self.links, MAX_LINKS, LINK_MAX)
        return self


class CareerArcRole(RoleContent):
    id: uuid.UUID
    stories: list[CareerArcStory] = Field(default_factory=list, max_length=MAX_STORIES_PER_ROLE)

    @model_validator(mode="after")
    def _within_limits(self) -> CareerArcRole:
        for name in ROLE_SHORT_FIELDS:
            _check_length(name, getattr(self, name), SHORT_FIELD_MAX)
        _check_length("overview", self.overview, OVERVIEW_MAX)
        _check_items("stack", self.stack, MAX_STACK, SKILL_MAX)
        _check_items("links", self.links, MAX_LINKS, LINK_MAX)
        for name in ROLE_DETAIL_FIELDS:
            _check_length(name, getattr(self, name), DETAIL_MAX)
        if self.team_size is not None and not 0 <= self.team_size <= MAX_TEAM_SIZE:
            raise ValueError(f"team_size must be between 0 and {MAX_TEAM_SIZE}")
        return self


class CareerArcStrength(BaseModel):
    id: uuid.UUID
    skill: str = Field(min_length=1)
    how_it_shows: str | None = None
    evidence: list[uuid.UUID] = Field(default_factory=list)
    source: Literal["written", "suggested", "accepted"] = "written"

    @model_validator(mode="after")
    def _within_limits(self) -> CareerArcStrength:
        _check_length("skill", self.skill, STRENGTH_SKILL_MAX)
        _check_length("how_it_shows", self.how_it_shows, HOW_IT_SHOWS_MAX)
        if len(self.evidence) > MAX_EVIDENCE:
            raise ValueError(f"evidence has more than {MAX_EVIDENCE} items")
        return self


class CareerArcRecognition(RecognitionContent):
    id: uuid.UUID

    @model_validator(mode="after")
    def _within_limits(self) -> CareerArcRecognition:
        for name in ("title", "issuer", "year", "link"):
            _check_length(name, getattr(self, name), RECOGNITION_FIELD_MAX)
        return self


class CareerArcDocument(BaseModel):
    schema_version: int = SCHEMA_VERSION
    story: str | None = Field(default=None, max_length=INTRO_MAX)
    looking_for: str | None = Field(default=None, max_length=LOOKING_FOR_MAX)
    themes: list[str] = Field(default_factory=list)
    principles: list[str] = Field(default_factory=list)
    skills: list[str] = Field(default_factory=list)
    not_looking_for: str | None = Field(default=None, max_length=NOT_LOOKING_FOR_MAX)
    working_style: WorkingStyle = Field(default_factory=WorkingStyle)
    recognition: list[CareerArcRecognition] = Field(
        default_factory=list, max_length=MAX_RECOGNITION
    )
    strengths: list[CareerArcStrength] = Field(default_factory=list, max_length=MAX_STRENGTHS)
    roles: list[CareerArcRole] = Field(default_factory=list, max_length=MAX_ROLES)

    @model_validator(mode="after")
    def _consistent(self) -> CareerArcDocument:
        for name in WORKING_STYLE_KEYS:
            _check_length(name, getattr(self.working_style, name), WORKING_STYLE_MAX)
        _check_items("themes", self.themes, MAX_THEMES, STATEMENT_MAX)
        _check_items("principles", self.principles, MAX_PRINCIPLES, STATEMENT_MAX)
        _check_items("skills", self.skills, MAX_SKILLS, SKILL_MAX)
        story_ids = {story.id for role in self.roles for story in role.stories}
        ids = [
            *(role.id for role in self.roles),
            *(story.id for role in self.roles for story in role.stories),
            *(strength.id for strength in self.strengths),
            *(item.id for item in self.recognition),
        ]
        if len(ids) != len(set(ids)):
            raise ValueError("ids must be unique")
        for strength in self.strengths:
            if not set(strength.evidence) <= story_ids:
                raise ValueError("a strength points at a story that does not exist")
        if self.story_count > MAX_STORIES_TOTAL:
            raise ValueError(f"more than {MAX_STORIES_TOTAL} stories")
        return self

    @property
    def story_count(self) -> int:
        return sum(len(role.stories) for role in self.roles)


class ParseWarning(BaseModel):
    item_id: uuid.UUID | None = None
    field: str | None = None
    reason: Literal[
        "number_not_in_source",
        "trimmed",
        "roles_dropped",
        "stories_dropped",
        "section_failed",
        "strengths_dropped",
    ]
    value: str | None = None


class CareerArcParseResult(BaseModel):
    document: CareerArcDocument
    warnings: list[ParseWarning] = Field(default_factory=list)


class CareerArcParseStart(BaseModel):
    run_id: uuid.UUID


class CareerArcParseRun(PipelineRunOut):
    stage: str | None = None
    done: int = 0
    total: int = 0
    result: CareerArcParseResult | None = None


def _check_length(name: str, value: str | None, limit: int) -> None:
    if value is not None and len(value) > limit:
        raise ValueError(f"{name} is longer than {limit} characters")


def _check_items(name: str, values: list[str], max_items: int, max_chars: int) -> None:
    if len(values) > max_items:
        raise ValueError(f"{name} has more than {max_items} items")
    for value in values:
        _check_length(name, value, max_chars)
