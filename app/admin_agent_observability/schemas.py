"""Shapes returned by inroad-agents `/v1/observability`. They are validated
here because peer output is untrusted, and they become the OpenAPI contract
the admin panel's typed client is generated from."""

from __future__ import annotations

from datetime import datetime
from decimal import Decimal
from typing import Any, Literal, Self
from uuid import UUID

from pydantic import BaseModel, Field, SecretStr, field_validator, model_validator


class AgentModelTotals(BaseModel):
    provider: str | None
    model: str | None
    calls: int
    failed_calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal | None


class AgentRunSummary(BaseModel):
    id: UUID
    kind: str
    status: str
    error: str | None
    journey: str | None
    thread_kind: str | None
    thread_id: str | None
    plan_id: UUID | None
    turn_id: str | None
    user_id: UUID | None
    user_name: str | None
    user_email: str | None
    started_at: datetime
    ended_at: datetime | None
    latency_ms: int | None
    calls: int
    failed_calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal | None
    models: list[AgentModelTotals]
    failed_children: int


class AgentRunPage(BaseModel):
    items: list[AgentRunSummary]
    next_cursor: str | None


class AgentCallSummary(BaseModel):
    id: UUID
    created_at: datetime
    step_id: UUID | None
    agent: str | None
    role: str | None
    provider: str | None
    model: str | None
    key_source: str | None
    prompt_name: str | None
    prompt_version: str | None
    input_tokens: int | None
    output_tokens: int | None
    cached_tokens: int | None
    reasoning_tokens: int | None
    tokens_estimated: bool
    cost_usd: Decimal | None
    latency_ms: int | None
    ttft_ms: int | None
    status: str
    error_class: str | None


class AgentStepNode(BaseModel):
    id: UUID
    parent_id: UUID | None
    kind: str
    name: str
    status: str
    error: str | None
    mission_id: str | None
    approval_id: str | None
    started_at: datetime
    ended_at: datetime | None
    latency_ms: int | None
    input: Any
    output: Any
    meta: dict[str, Any] | None
    # Data calls only: plain words such as "Read companies" and "12 results".
    label: str | None = None
    summary: str | None = None
    calls: list[AgentCallSummary]
    children: list[AgentStepNode]


class AgentRunTree(BaseModel):
    run: AgentRunSummary
    input: Any
    output: Any
    calls: list[AgentCallSummary]
    steps: list[AgentStepNode]


class AgentCallDetail(AgentCallSummary):
    job_id: UUID | None
    mission_id: str | None
    user_id: UUID | None
    user_name: str | None
    user_email: str | None
    journey: str | None
    thread_kind: str | None
    thread_id: str | None
    plan_id: UUID | None
    turn_id: str | None
    input: Any
    output: Any
    tools: Any


class AgentFailedCall(AgentCallSummary):
    job_id: UUID | None
    user_id: UUID | None
    user_name: str | None
    user_email: str | None
    journey: str | None


class AgentFailurePage(BaseModel):
    items: list[AgentFailedCall]
    next_cursor: str | None


class AgentUsageRow(BaseModel):
    key: str | None
    calls: int
    failed_calls: int
    input_tokens: int
    output_tokens: int
    cost_usd: Decimal | None
    avg_latency_ms: int | None = None
    slowest_latency_ms: int | None = None


class AgentUsage(BaseModel):
    group_by: str
    rows: list[AgentUsageRow]


class AgentUserUsage(BaseModel):
    user_id: UUID
    user_name: str | None
    user_email: str | None
    totals: list[AgentUsageRow]
    runs: AgentRunPage


class AgentPerson(BaseModel):
    user_id: UUID
    user_name: str | None
    user_email: str | None
    goals: int
    threads: int
    runs: int
    failed_runs: int
    last_at: datetime


class AgentPeoplePage(BaseModel):
    items: list[AgentPerson]


class AgentGoalSummary(BaseModel):
    goal_id: UUID | None
    title: str | None
    journey: str | None
    threads: int
    turns: int
    failed_turns: int
    started_at: datetime
    last_at: datetime


class AgentPersonGoals(BaseModel):
    user_id: UUID
    user_name: str | None
    user_email: str | None
    goals: list[AgentGoalSummary]


class AgentThreadSummary(BaseModel):
    thread_id: str
    thread_kind: str | None
    title: str
    goal_id: UUID | None
    goal_title: str | None
    parent_thread_id: str | None
    turns: int
    failed_turns: int
    last_status: str
    started_at: datetime
    last_at: datetime


class AgentThreadList(BaseModel):
    items: list[AgentThreadSummary]


class AgentStepBrief(BaseModel):
    name: str
    kind: str
    status: str
    error: str | None
    latency_ms: int | None
    # Data calls only: what was sent and what came back (secrets already hidden by
    # inroad-agents), in plain words.
    input: Any = None
    output: Any = None
    label: str | None = None
    summary: str | None = None


class AgentTurnRun(BaseModel):
    job_id: UUID
    kind: str
    status: str
    error: str | None
    started_at: datetime
    latency_ms: int | None
    agents: list[AgentStepBrief]
    calls: list[AgentCallSummary]


class AgentTurn(BaseModel):
    key: str
    started_at: datetime
    status: str
    error: str | None
    latency_ms: int | None
    asked: str | None
    answer: str | None
    runs: list[AgentTurnRun]


class AgentThreadDetail(BaseModel):
    user_id: UUID
    user_name: str | None
    user_email: str | None
    thread: AgentThreadSummary
    parent: AgentThreadSummary | None
    children: list[AgentThreadSummary]
    turns: list[AgentTurn]


class AgentEvalRun(BaseModel):
    id: UUID
    kind: str
    label: str | None
    provider: str | None
    model: str | None
    status: str
    started_at: datetime
    ended_at: datetime | None
    cases: int
    passed: int
    failed: int
    pass_rate: float | None
    avg_latency_ms: int | None
    slowest_latency_ms: int | None
    # Set when another model scored the run; `provider` and `model` are what was scored.
    judge_provider: str | None = None
    judge_model: str | None = None
    not_scored: int = 0
    judge_tokens: int | None = None
    batch_id: UUID | None = None


class AgentEvalRunPage(BaseModel):
    items: list[AgentEvalRun]
    next_cursor: str | None
    kinds: list[str]


class AgentEvalCase(BaseModel):
    case: str
    passed: bool
    score: Decimal | None
    reason: str | None
    latency_ms: int | None
    expected: Any = None
    got: Any = None
    user_id: UUID | None
    thread_id: str | None
    job_id: UUID | None


class AgentEvalRunDetail(BaseModel):
    run: AgentEvalRun
    cases: list[AgentEvalCase]


class AgentEvalCaseChange(BaseModel):
    case: str
    # worse, better, same, new (only in the second run) or missing (only in the first).
    change: str
    base: AgentEvalCase | None
    target: AgentEvalCase | None


class AgentEvalComparison(BaseModel):
    base: AgentEvalRun
    target: AgentEvalRun
    worse: int
    better: int
    same: int
    new: int
    missing: int
    cases: list[AgentEvalCaseChange]


class AgentEvalTrendPoint(BaseModel):
    id: UUID
    kind: str
    model: str | None
    started_at: datetime
    cases: int
    passed: int
    pass_rate: float | None
    avg_latency_ms: int | None


class AgentEvalTrend(BaseModel):
    points: list[AgentEvalTrendPoint]


JudgeProvider = Literal["openai", "anthropic", "gemini", "qwen"]


class AgentJudgeProvider(BaseModel):
    id: JudgeProvider
    label: str
    # A key for it is set up in inroad-agents, so none has to be typed.
    saved_key: bool
    default_model: str | None


class AgentJudgeSetup(BaseModel):
    available: bool
    reason: Literal["production", "recording_off"] | None
    providers: list[AgentJudgeProvider]
    running_batch: UUID | None


class _WithKey(BaseModel):
    """A typed key goes on to inroad-agents for this one request. It is never kept, logged
    or sent back."""

    provider: JudgeProvider
    api_key: SecretStr | None = Field(default=None, max_length=400)

    @field_validator("api_key")
    @classmethod
    def _one_plain_word(cls, key: SecretStr | None) -> SecretStr | None:
        text = key.get_secret_value().strip() if key else ""
        if not text:
            return None
        if not all("!" <= char <= "~" for char in text):
            raise ValueError("The API key has spaces or unusual characters in it")
        return SecretStr(text)

    def for_agents(self) -> dict[str, Any]:
        """The body inroad-agents takes, the only place the key is written out."""
        key = self.api_key.get_secret_value() if self.api_key else None
        return {**self.model_dump(exclude={"api_key"}), "api_key": key}


class AgentJudgeModelsRequest(_WithKey):
    pass


class AgentJudgeModels(BaseModel):
    models: list[str]


class AgentJudgePick(_WithKey):
    model: str = Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9._:/-]+$")


class AgentJudgeStart(BaseModel):
    judges: list[AgentJudgePick] = Field(min_length=1, max_length=4)
    # The newest turns to score, and how far back to look for them.
    limit: int = Field(default=20, ge=1, le=50)
    days: int = Field(default=30, ge=1, le=90)

    @model_validator(mode="after")
    def _each_model_once(self) -> Self:
        if len({(j.provider, j.model) for j in self.judges}) != len(self.judges):
            raise ValueError("Each model can be chosen only once")
        return self


class AgentJudgeStarted(BaseModel):
    batch_id: UUID


class AgentJudgeProgress(BaseModel):
    provider: str
    model: str
    status: Literal["waiting", "running", "done", "failed"]
    scored: int
    not_scored: int
    passed: int
    error: str | None
    run_id: UUID | None


class AgentJudgeBatch(BaseModel):
    id: UUID
    status: Literal["running", "done", "failed"]
    error: str | None
    limit: int
    days: int
    started_at: datetime
    ended_at: datetime | None
    # Unknown until the turns have been read.
    turns: int | None
    left_out: int
    judges: list[AgentJudgeProgress]
