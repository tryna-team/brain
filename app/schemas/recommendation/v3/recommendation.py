from datetime import date, datetime, time
import re
from typing import Literal
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator, model_validator
from app.schemas.event_preview import EventPreviewResponse

HARNESS_VERSION = "0.12.1"


class Model(BaseModel):
    model_config = ConfigDict(populate_by_name=True, str_strip_whitespace=True)


class EventInput(Model):
    title: str | None = None
    start_date: date = Field(alias="startDate")
    start_time: time | None = Field(default=None, alias="startTime")
    end_date: date | None = Field(default=None, alias="endDate")
    end_time: time | None = Field(default=None, alias="endTime")
    is_all_day: bool = Field(default=False, alias="isAllDay")
    timezone: str = "Asia/Seoul"
    place: str | None = None
    description: str | None = None

    @field_validator("start_date", "end_date", mode="before")
    @classmethod
    def normalize_date(cls, value):
        if isinstance(value, str) and re.fullmatch(r"\d{6}|\d{8}", value):
            value = "20" + value if len(value) == 6 else value
            return f"{value[:4]}-{value[4:6]}-{value[6:]}"
        return value

    @field_validator("timezone")
    @classmethod
    def valid_timezone(cls, value):
        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError) as exc:
            raise ValueError("timezone must be a valid IANA timezone.") from exc
        return value

    @model_validator(mode="after")
    def valid_interval(self):
        if self.is_all_day and (self.start_time is not None or self.end_time is not None):
            raise ValueError("All-day events must not include times.")
        if self.end_time is not None and (self.end_date is None or self.start_time is None):
            raise ValueError("endTime requires endDate and startTime.")
        for value in (self.start_time, self.end_time):
            if value is not None and value.tzinfo is not None:
                raise ValueError("Use local time without an offset and supply timezone separately.")
        if self.end_date is not None:
            if self.end_date < self.start_date:
                raise ValueError("endDate must not precede startDate.")
            if self.end_date == self.start_date and self.end_time is not None and self.end_time < self.start_time:
                raise ValueError("End must not precede start.")
        return self


class WeatherContext(Model):
    location: str = Field(min_length=1)
    summary: str = Field(min_length=1)
    valid_from: datetime = Field(alias="validFrom")
    valid_until: datetime = Field(alias="validUntil")

    @model_validator(mode="after")
    def valid_window(self):
        if self.valid_from.tzinfo is None or self.valid_until.tzinfo is None:
            raise ValueError("Weather validity timestamps require timezone offsets.")
        if self.valid_until <= self.valid_from:
            raise ValueError("Weather validity window must be positive.")
        return self


class MapContext(Model):
    location: str = Field(min_length=1)
    summary: str = Field(min_length=1)


class RecommendationRequest(Model):
    request_id: str = Field(alias="requestId", min_length=1)
    owner_id: str = Field(alias="ownerId", min_length=1)
    temp_event_id: str | None = Field(default=None, alias="tempEventId", min_length=1)
    event_id: str | None = Field(default=None, alias="eventId", min_length=1)
    draft_revision: int = Field(alias="draftRevision", ge=0)
    original_text: str | None = Field(default=None, alias="originalText")
    event: EventInput
    parsing_result: EventPreviewResponse | None = Field(default=None, alias="parsingResult")
    weather_context: WeatherContext | None = Field(default=None, alias="weatherContext")
    map_context: MapContext | None = Field(default=None, alias="mapContext")
    origin: str | None = None
    nearby_events: list[EventInput] = Field(default_factory=list, alias="nearbyEvents", max_length=10)
    user_context: str | None = Field(default=None, alias="userContext")

    @model_validator(mode="after")
    def identity(self):
        if (self.temp_event_id is None) == (self.event_id is None):
            raise ValueError("Exactly one of tempEventId and eventId is required.")
        if self.owner_id == 'GLOBAL':
            raise ValueError('GLOBAL is reserved and cannot be an owner ID.')
        return self


class RawHarnessOutput(Model):
    message: str | None
    items: list[JsonValue]


class HarnessItem(Model):
    model_config = ConfigDict(populate_by_name=True, str_strip_whitespace=True, extra="forbid")
    title: str = Field(min_length=1, strict=True)
    offset_days: int = Field(alias="offsetDays", ge=0, strict=True)

    # Defer semantic knowledge validation so usable recommendations survive errors.
    activity: JsonValue = None
    action: JsonValue = None
    candidateKey: JsonValue = None
    conditionCode: JsonValue = None


class RecommendationActivity(Model):
    activity_id: str | None = Field(default=None, alias="activityId",
        description="조회로 확인된 기존 Activity ID. 신규 제안은 저장 여부와 관계없이 null.")
    name: str
    description: str | None = None
    resolution: Literal["EXISTING", "NEW"]


class RecommendationItem(Model):
    id: UUID
    title: str = Field(min_length=1)
    due_date: date = Field(alias="dueDate")
    due_time: None = Field(default=None, alias="dueTime")
    source: Literal["NEO4J", "LLM", "UNKNOWN"] = Field(default="UNKNOWN",
        description="NEO4J: 조회 후보 선택, LLM: 신규 추천 생성, UNKNOWN: 저장용 지식 검증 실패. 저장 성공 여부와는 별개.")
    activity: RecommendationActivity | None = Field(default=None,
        description="추천에 연결된 검증된 활동. 검증 실패 시 null.")


class Issue(Model):
    code: str
    message: str


class Processing(Model):
    duration_ms: int = Field(alias="durationMs", ge=0)
    llm_duration_ms: int = Field(alias="llmDurationMs", ge=0)
    llm_attempt_count: int = Field(alias="llmAttemptCount", ge=0, le=1)


class RecommendationResponse(Model):
    contract_version: Literal["3.0"] = Field(default="3.0", alias="contractVersion")
    harness_version: Literal["0.12.1"] = Field(default=HARNESS_VERSION, alias="harnessVersion")
    request_id: str = Field(alias="requestId")
    temp_event_id: str | None = Field(default=None, alias="tempEventId")
    event_id: str | None = Field(default=None, alias="eventId")
    draft_revision: int = Field(alias="draftRevision")
    status: Literal["READY", "EMPTY", "PARTIAL", "ERROR"]
    event: EventInput
    message: str | None = None
    items: list[RecommendationItem] = Field(default_factory=list, max_length=4)
    warnings: list[Issue] = Field(default_factory=list)
    error: Issue | None = None
    processing: Processing

    @model_validator(mode="after")
    def consistency(self):
        if (self.temp_event_id is None) == (self.event_id is None):
            raise ValueError("Exactly one event identifier is required.")
        if self.status in ("READY", "PARTIAL"):
            if not self.items or not self.message or not self.message.strip():
                raise ValueError("READY/PARTIAL requires items and message.")
        elif self.items or self.message is not None:
            raise ValueError("EMPTY/ERROR requires no items and a null message.")
        if (self.status == "ERROR") != (self.error is not None):
            raise ValueError("Only ERROR requires error.")
        if self.status == "PARTIAL" and not self.warnings:
            raise ValueError("PARTIAL requires warnings.")
        if len({item.id for item in self.items}) != len(self.items):
            raise ValueError("Item IDs must be unique.")
        return self
