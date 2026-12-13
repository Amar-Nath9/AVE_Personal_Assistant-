"""Strict contracts for the negotiated operator extension."""
from datetime import timedelta
from typing import Annotated, Literal
import unicodedata

from pydantic import BeforeValidator, Field, field_validator, model_validator

from .client import ApprovalBinding, ChatAdmission, Hash, Time, UID, UID4
from .models import Contract

Mode = Literal["STRICT", "TRUSTED_AUTO"]
Privacy = Literal["STRICT", "ALLOW_CLOUD"]
JobState = Literal["queued", "running", "awaiting_approval", "completed", "failed", "cancelled"]
Terminal = Literal["completed", "failed", "cancelled"]
Code = Literal["policy_blocked", "forbidden", "unavailable", "expired", "denied",
               "effect_unknown", "cancelled", "invalid_plan"]
Step = Annotated[int, Field(ge=0, le=7)]
Version = Annotated[int, Field(ge=0, le=2**63 - 1)]
Alias = Annotated[str, Field(pattern=r"^[a-z0-9_-]{1,64}$")]
ApprovalAction = Literal["calendar.update", "email.send", "tasks.complete", "node.run_script"]


def nfc(value):
    if isinstance(value, str):
        value = unicodedata.normalize("NFC", value)
        if not value.strip() or any(unicodedata.category(c) == "Cs" or c == "\x00" for c in value):
            raise ValueError("Invalid text")
    return value


def text_field(size):
    return Annotated[str, Field(min_length=1, max_length=size), BeforeValidator(nfc)]


Short = text_field(160)
Body = text_field(2048)


class PolicyView(Contract):
    action_mode: Mode
    privacy_mode: Privacy
    version: Version


class PolicyUpdate(Contract):
    action_mode: Mode
    privacy_mode: Privacy
    expected_version: Version


class EvidenceFact(Contract):
    source: Literal["knowledge", "web", "calendar", "email", "tasks"]
    ref: UID
    revision: text_field(80)
    fact: text_field(256)


class SearchArgs(Contract):
    query: Short


class CalendarListArgs(Contract):
    calendar: Alias
    from_: Time = Field(alias="from")
    to: Time

    @model_validator(mode="after")
    def range(self):
        if not timedelta(0) < self.to - self.from_ <= timedelta(days=31):
            raise ValueError("Invalid date range")
        return self


class CalendarUpdateArgs(Contract):
    calendar: Alias
    event: Alias
    title: Short
    start: Time
    end: Time

    @model_validator(mode="after")
    def range(self):
        if not timedelta(0) < self.end - self.start <= timedelta(days=31):
            raise ValueError("Invalid date range")
        return self


class EmailListArgs(Contract):
    folder: Alias
    limit: Annotated[int, Field(ge=1, le=10)]


class EmailSendArgs(Contract):
    to: Alias
    subject: Short
    text: Body


class TasksListArgs(Contract):
    list: Alias


class TasksCompleteArgs(TasksListArgs):
    task: Alias


class ScriptArgs(Contract):
    script: Alias
    sha256: Hash


class SearchCall(Contract):
    tool: Literal["web.search"]
    args: SearchArgs


class CalendarListCall(Contract):
    tool: Literal["calendar.list"]
    args: CalendarListArgs


class CalendarUpdateCall(Contract):
    tool: Literal["calendar.update"]
    args: CalendarUpdateArgs


class EmailListCall(Contract):
    tool: Literal["email.list"]
    args: EmailListArgs


class EmailSendCall(Contract):
    tool: Literal["email.send"]
    args: EmailSendArgs


class TasksListCall(Contract):
    tool: Literal["tasks.list"]
    args: TasksListArgs


class TasksCompleteCall(Contract):
    tool: Literal["tasks.complete"]
    args: TasksCompleteArgs


class ScriptCall(Contract):
    tool: Literal["node.run_script"]
    args: ScriptArgs


ToolCall = Annotated[SearchCall | CalendarListCall | CalendarUpdateCall | EmailListCall |
                     EmailSendCall | TasksListCall | TasksCompleteCall | ScriptCall,
                     Field(discriminator="tool")]


class JobSubmit(Contract):
    request_id: UID4
    target_device_id: UID
    intent: text_field(512)
    allowed_steps: Annotated[list[ToolCall], Field(min_length=1, max_length=8)]


class JobView(Contract):
    job_id: UID
    state: JobState
    step: Annotated[int, Field(ge=0, le=8)]
    total: Annotated[int, Field(ge=1, le=8)]
    updated_at: Time
    error: Code | None


class StepResult(Contract):
    step_no: Step
    summary: text_field(256)


class JobResult(JobView):
    results: Annotated[list[StepResult], Field(max_length=8)]


class JobNotice(Contract):
    job_id: UID
    state: Terminal
    updated_at: Time
    error: Code | None


class JobAck(Contract):
    job_id: UID


class RealApprovalCard(ApprovalBinding):
    action: ApprovalAction
    action_summary: Short
    risk_tier: Literal["high"]
    created_at: Time
    expires_at: Time
    state: Literal["pending", "approved", "denied", "expired"]
    step_no: Step
    details: ToolCall
    resolved_resources: dict[Alias, Short]
    registry_digest: Hash

    @model_validator(mode="after")
    def binding(self):
        if self.expires_at - self.created_at != timedelta(seconds=60) or self.details.tool != self.action:
            raise ValueError("Invalid approval binding")
        return self


class RealDecisionReceipt(Contract):
    decision_id: UID4
    card: RealApprovalCard
    decided_at: Time


class EffectCheck(Contract):
    lease_id: UID
    digest: Hash


class CloudRelease(Contract):
    provider: Literal["openai", "anthropic"]
    origin: text_field(256)


class OperatorChatAdmission(ChatAdmission):
    cloud_release: CloudRelease | None = None


class OperatorChatFrame(Contract):
    v: Literal[1]
    type: Literal["chat.request"]
    payload: OperatorChatAdmission

    @field_validator("v", mode="before")
    @classmethod
    def strict_version(cls, value):
        if type(value) is not int:
            raise ValueError("Expected integer version")
        return value


class JobTerminalFrame(Contract):
    v: Literal[1]
    type: Literal["job.terminal"]
    payload: JobNotice


class RealApprovalFrame(Contract):
    v: Literal[1]
    type: Literal["approval.card"]
    payload: RealApprovalCard


MODELS = {model.__name__: model for model in (
    PolicyView, PolicyUpdate, EvidenceFact, JobSubmit, JobView, JobResult, JobNotice, JobAck,
    RealApprovalCard, RealDecisionReceipt, EffectCheck, CloudRelease, OperatorChatFrame,
    JobTerminalFrame, RealApprovalFrame,
)}
MODELS["ToolCall"] = ToolCall
