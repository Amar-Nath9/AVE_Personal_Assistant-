"""Strict JSON contracts shared by the hub and nodes."""

from datetime import datetime, timezone
from enum import StrEnum
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, AwareDatetime, BaseModel, ConfigDict, Field, UUID4, field_validator


class DeviceOS(StrEnum):
    WINDOWS = "windows"
    LINUX = "linux"
    MACOS = "macos"
    ANDROID = "android"
    IOS = "ios"


class DeviceStatus(StrEnum):
    ONLINE = "online"
    SLEEPING = "sleeping"
    OFFLINE = "offline"


def utc(value: datetime) -> datetime:
    return value.astimezone(timezone.utc)


Timestamp = Annotated[AwareDatetime, AfterValidator(utc)]
Scope = Literal["node:heartbeat", "node:connect", "devices:read", "sync:write", "knowledge:read", "client:chat", "client:voice", "approvals:write", "approvals:preview", "jobs:read", "jobs:write", "policy:read", "policy:write", "node:execute", "clipboard:read", "clipboard:write"]
AuditEvent = Literal["heartbeat", "ws.open", "ws.close", "presence.expire", "sync.accept", "knowledge.search", "approval.preview", "approval.approve", "approval.deny", "approval.expire", "approval.request", "policy.change", "policy.block", "job.submit", "job.reserve", "job.finish", "auth.pair", "auth.refresh", "auth.revoke"]
ToolName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_.-]{0,63}$")]


class Contract(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class NodeCapabilities(Contract):
    cpu_cores: Annotated[int, Field(ge=1, le=4096)]
    memory_bytes: Annotated[int, Field(ge=1, le=2**63 - 1)]
    tools: Annotated[list[ToolName], Field(max_length=64)]

    @field_validator("tools")
    @classmethod
    def unique_tools(cls, tools: list[str]) -> list[str]:
        if len(set(tools)) != len(tools):
            raise ValueError("Duplicate tool name")
        return tools


class NodeHeartbeat(Contract):
    device_id: UUID
    os: DeviceOS
    status: DeviceStatus
    capabilities: NodeCapabilities

    @field_validator("status")
    @classmethod
    def reported_status(cls, status: DeviceStatus) -> DeviceStatus:
        if status == DeviceStatus.OFFLINE:
            raise ValueError("Offline is assigned by the hub")
        return status


class DeviceClaims(Contract):
    iss: Literal["ave-hub"]
    aud: Literal["ave-api"]
    sub: UUID
    login: Annotated[str, Field(min_length=1, max_length=254)]
    scopes: Annotated[list[Scope], Field(max_length=16)]
    iat: int
    nbf: int
    exp: int
    jti: UUID

    @field_validator('scopes')
    @classmethod
    def unique_scopes(cls, scopes):
        if len(set(scopes)) != len(scopes):
            raise ValueError('Duplicate scope')
        return scopes


class UnifiedMessage(Contract):
    message_id: UUID
    session_id: UUID
    source_device_id: UUID
    sent_at: Timestamp
    text: Annotated[str, Field(min_length=1, max_length=8192)]


class ApprovalCallback(Contract):
    approval_id: UUID
    job_id: UUID
    target_device_id: UUID
    approver_device_id: UUID
    decision: Literal["approve", "deny"]
    action_sha256: Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
    decided_at: Timestamp


class AuditRecord(Contract):
    audit_id: UUID
    recorded_at: Timestamp
    request_id: UUID
    device_id: UUID
    event: AuditEvent
    status: DeviceStatus


class DeviceView(Contract):
    device_id: UUID
    name: str
    os: DeviceOS
    status: DeviceStatus
    last_seen_at: Timestamp | None
    capabilities: NodeCapabilities | None


class HeartbeatFrame(Contract):
    nonce: UUID4
    timestamp: int
    heartbeat: NodeHeartbeat
