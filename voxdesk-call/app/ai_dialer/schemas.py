"""Strict, bounded request/response models for a future AI Dialer API.

These models validate shapes, not authorization, tenant ownership, billing,
consent evidence, legal calling hours, transactional state or live-provider
safety. They are not wired to a router. A validated LaunchIn is not permission
to dial. Cross-record graph and pool validation belongs to the launch service.
"""
from __future__ import annotations

from datetime import datetime
from typing import Annotated, Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator


NonEmpty = Annotated[str, Field(min_length=1, max_length=200)]
Key = Annotated[str, Field(min_length=1, max_length=80, pattern=r"^[A-Za-z0-9_-]+$")]


def _timezone(value: str) -> str:
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise ValueError("must be an IANA timezone") from exc
    return value


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and (value.tzinfo is None or value.utcoffset() is None):
        raise ValueError("timestamp must include a timezone")
    return value


class StrictModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid", validate_default=True, str_strip_whitespace=True)


class CampaignCreate(StrictModel):
    name: NonEmpty
    type: Literal["standard", "auto_enroll"] = "standard"
    timezone: str = "America/Los_Angeles"

    _valid_timezone = field_validator("timezone")(_timezone)


class CampaignUpdate(StrictModel):
    name: NonEmpty | None = None
    max_concurrency: Annotated[int, Field(ge=1, le=100_000)] | None = None
    provider_cps: Annotated[int, Field(ge=1, le=100_000)] | None = None


class FilterTermIn(StrictModel):
    field: NonEmpty
    op: Literal["=", "≠", ">", "≥", "<", "≤", "contains", "not_contains", "exists", "not_exists"]
    value: str | int | float | bool | None = None

    @model_validator(mode="after")
    def comparison_requires_value(self) -> FilterTermIn:
        if self.op not in ("exists", "not_exists") and self.value is None:
            raise ValueError("comparison requires a value")
        if isinstance(self.value, float):
            import math
            if not math.isfinite(self.value):
                raise ValueError("value must be finite")
        return self


class ContactFilter(StrictModel):
    source: Literal["csv", "xlsx", "filter"]
    terms: Annotated[list[FilterTermIn], Field(max_length=100)] = Field(default_factory=list)


class DestinationIn(StrictModel):
    type: Literal["node", "end", "end_success"]
    node_key: Key | None = None

    @model_validator(mode="after")
    def valid_target(self) -> DestinationIn:
        if (self.type == "node") != (self.node_key is not None):
            raise ValueError("node destination requires a key; end destinations cannot have one")
        return self


class MetricIn(StrictModel):
    variable: NonEmpty
    op: Literal["=", "≠", ">", "≥", "<", "≤", "contains", "not_contains", "exists", "not_exists"]
    value: str | int | float | bool | None = None

    @model_validator(mode="after")
    def valid_value(self) -> MetricIn:
        FilterTermIn(field=self.variable, op=self.op, value=self.value)
        return self


class OutcomeIn(StrictModel):
    id: Key
    name: NonEmpty
    condition_type: Literal["metrics", "prompt"]
    metrics: Annotated[list[MetricIn], Field(max_length=100)] = Field(default_factory=list)
    prompt: Annotated[str, Field(max_length=4000)] | None = None
    destination: DestinationIn
    delay_s: Annotated[int, Field(ge=0)] = 0

    @model_validator(mode="after")
    def valid_condition(self) -> OutcomeIn:
        if self.condition_type == "metrics" and (not self.metrics or self.prompt is not None):
            raise ValueError("metrics condition needs metrics and no prompt")
        if self.condition_type == "prompt" and (not self.prompt or self.metrics):
            raise ValueError("prompt condition needs a prompt and no metrics")
        return self


class AttemptIn(StrictModel):
    delay_s: Annotated[int, Field(ge=0)] = 0
    leave_voicemail: StrictBool = False
    voicemail_mode: Literal["agent_default", "static", "prompt"] = "agent_default"
    voicemail_text: Annotated[str, Field(max_length=4000)] | None = None

    @model_validator(mode="after")
    def valid_voicemail(self) -> AttemptIn:
        if self.leave_voicemail and self.voicemail_mode in ("static", "prompt") and not self.voicemail_text:
            raise ValueError("voicemail text or prompt is required")
        return self


class SequenceNodeIn(StrictModel):
    key: Key
    name: NonEmpty
    channel: Literal["call", "sms"]
    agent_id: NonEmpty
    agent_version_mode: Literal["specific", "latest_published", "tag", "latest_created"] = "latest_published"
    agent_version_ref: Annotated[str, Field(min_length=1, max_length=200)] | None = None
    attempts: Annotated[list[AttemptIn], Field(min_length=1)]
    outcomes: Annotated[list[OutcomeIn], Field(max_length=500)] = Field(default_factory=list)
    no_response: DestinationIn = Field(default_factory=lambda: DestinationIn(type="end"))

    @model_validator(mode="after")
    def valid_node(self) -> SequenceNodeIn:
        if self.attempts[0].delay_s != 0:
            raise ValueError("first attempt must be immediate")
        if self.no_response.type == "end_success":
            raise ValueError("No Response cannot end successfully")
        if self.agent_version_mode in ("specific", "tag") and not self.agent_version_ref:
            raise ValueError("specific or tag mode requires a reference")
        return self


class SequenceNodeOut(SequenceNodeIn):
    pass


class ComplianceChecksIn(StrictModel):
    internal_dnc: StrictBool = False
    federal_dnc: StrictBool = False
    state_dnc: StrictBool = False
    reassigned: StrictBool = False
    litigator: StrictBool = False
    landline: StrictBool = False
    voip: StrictBool = False
    consent_lookback_days: Annotated[int, Field(ge=0, le=36500)] = 30
    max_snapshot_age_days: Annotated[int, Field(ge=0, le=36500)] = 31


class WindowIn(StrictModel):
    weekday: Annotated[int, Field(ge=0, le=6)]
    start_minute: Annotated[int, Field(ge=0, lt=1440)]
    end_minute: Annotated[int, Field(gt=0, le=1440)]

    @model_validator(mode="after")
    def valid_window(self) -> WindowIn:
        if self.start_minute >= self.end_minute or self.start_minute % 15 or self.end_minute % 15:
            raise ValueError("windows must be increasing 15-minute increments within a day")
        return self


class CallingWindowIn(StrictModel):
    timezone_mode: Literal["contact_local", "dynamic_variable", "fixed"] = "contact_local"
    timezone: str = "America/Los_Angeles"
    dynamic_variable: NonEmpty | None = None
    windows: Annotated[list[WindowIn], Field(min_length=1, max_length=100)]

    _valid_timezone = field_validator("timezone")(_timezone)

    @model_validator(mode="after")
    def valid_windows(self) -> CallingWindowIn:
        if self.timezone_mode == "dynamic_variable" and self.dynamic_variable is None:
            raise ValueError("dynamic timezone mode requires a variable")
        for day in range(7):
            intervals = sorted((w.start_minute, w.end_minute) for w in self.windows if w.weekday == day)
            if any(a[1] > b[0] for a, b in zip(intervals, intervals[1:])):
                raise ValueError("overlapping windows")
        return self


class PacingIn(StrictModel):
    max_concurrency: Annotated[int, Field(ge=1, le=100_000)]
    provider_cps: Annotated[int, Field(ge=1, le=100_000)]


class NumberIn(StrictModel):
    number_id: NonEmpty
    is_default: StrictBool = False


class NumbersIn(StrictModel):
    mode: Literal["local_presence", "round_robin"] = "local_presence"
    numbers: Annotated[list[NumberIn], Field(min_length=1, max_length=500)]

    @model_validator(mode="after")
    def unique_numbers(self) -> NumbersIn:
        ids = [n.number_id for n in self.numbers]
        if len(ids) != len(set(ids)):
            raise ValueError("duplicate numbers")
        if sum(n.is_default for n in self.numbers) != 1:
            raise ValueError("exactly one default number is required")
        return self


class LaunchIn(StrictModel):
    timing: Literal["now", "scheduled"]
    scheduled_at: datetime | None = None
    consent_confirmed: StrictBool
    verify_new_us_numbers: StrictBool = True

    _aware_schedule = field_validator("scheduled_at")(_aware)

    @field_validator("consent_confirmed")
    @classmethod
    def consent_must_be_confirmed(cls, value: bool) -> bool:
        if not value:
            raise ValueError("consent must be confirmed")
        return value

    @model_validator(mode="after")
    def timing_matches_timestamp(self) -> LaunchIn:
        if (self.timing == "scheduled") != (self.scheduled_at is not None):
            raise ValueError("scheduled timing requires a timestamp; now must not include one")
        return self


class ContactOut(StrictModel):
    id: NonEmpty
    stage: Literal["validating", "enrolled", "in_progress", "completed", "enroll_failed", "stopped", "failed"]
    stage_reason: Annotated[str, Field(max_length=500)] | None = None
    current_node_key: Key | None = None
    next_attempt_at: datetime | None = None

    _aware_attempt = field_validator("next_attempt_at")(_aware)


class AnalyticsOut(StrictModel):
    dialed: Annotated[int, Field(ge=0)]
    connected: Annotated[int, Field(ge=0)]
    converted: Annotated[int, Field(ge=0)]
    conversion_rate: Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)] | None
    disposition_edges: list[dict[str, Any]] = Field(default_factory=list)
