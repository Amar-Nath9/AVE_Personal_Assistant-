"""Strict Milestone 2B objects shared with the native client."""
import base64
import binascii
from datetime import datetime, timedelta
import json
import re
import struct
from typing import Annotated, Literal
from uuid import UUID

from pydantic import BeforeValidator, Field, TypeAdapter, model_validator

from .knowledge import FilePath
from .models import Contract, DeviceOS, DeviceStatus

UUID_PATTERN = r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$"
TIME_PATTERN = r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$"


def canonical_uuid(value):
    if isinstance(value, UUID):
        return value
    if isinstance(value, str) and re.fullmatch(UUID_PATTERN, value):
        return UUID(value)
    raise ValueError("Invalid UUID")


def uuid4_value(value):
    result = canonical_uuid(value)
    if result.version != 4:
        raise ValueError("Invalid UUIDv4")
    return result


def utc_time(value):
    if isinstance(value, str) and re.fullmatch(TIME_PATTERN, value):
        return datetime.fromisoformat(value)
    if isinstance(value, datetime) and value.utcoffset() == timedelta(0):
        return value
    raise ValueError("Expected UTC timestamp")


UID = Annotated[UUID, BeforeValidator(canonical_uuid)]
UID4 = Annotated[UUID, BeforeValidator(uuid4_value)]
Time = Annotated[datetime, BeforeValidator(utc_time)]
Hash = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Index = Annotated[int, Field(ge=0, le=2147483647)]
Text = Annotated[str, Field(min_length=1, max_length=512)]
Answer = Annotated[str, Field(min_length=1, max_length=4096)]
ErrorCode = Literal["unauthenticated", "forbidden", "replay", "invalid_body", "too_large",
                    "unsupported_media", "busy", "unavailable", "filter_required", "limit_exceeded",
                    "empty_transcript", "decision_conflict", "expired", "not_found", "interrupted"]


class ChatRequest(Contract):
    request_id: UID4
    query: Text

    @model_validator(mode="after")
    def nonblank(self):
        if not self.query.strip():
            raise ValueError("Blank question")
        return self


class ChatCitation(Contract):
    point_id: UID
    device_id: UID
    path: FilePath
    revision: Annotated[int, Field(ge=1, le=2**63-1)]
    file_sha256: Hash
    chunk_sha256: Hash
    chunk_index: Annotated[int, Field(ge=0, le=511)]
    excerpt: Text
    file_mtime: Time
    hub_published_at: Time
    source_status: DeviceStatus
    profile: Literal["bge384-bm25-en-v1"]


Citations = Annotated[list[ChatCitation], Field(max_length=5)]


class ChatStreamChunk(Contract):
    request_id: UID4
    index: Index
    kind: Literal["token", "done"]
    text: Annotated[str, Field(max_length=4096)]
    citations: Citations

    @model_validator(mode="after")
    def chunk_shape(self):
        if (self.kind == "token" and (not self.text or self.citations)) or (self.kind == "done" and self.text):
            raise ValueError("Invalid stream chunk")
        return self


class DeviceSummary(Contract):
    device_id: UID
    name: Annotated[str, Field(min_length=1, max_length=80)]
    os: DeviceOS
    status: DeviceStatus
    last_seen_at: Time | None


class DevicePresenceSnapshot(Contract):
    observed_at: Time
    devices: Annotated[list[DeviceSummary], Field(max_length=1024)]

    @model_validator(mode="after")
    def device_order(self):
        ordered = [(device.name, str(device.device_id)) for device in self.devices]
        if ordered != sorted(ordered) or len({key for _, key in ordered}) != len(ordered):
            raise ValueError("Invalid snapshot order")
        return self


def pcm_wave_rate(wav):
    if len(wav) < 44:
        raise ValueError("Short WAV")
    riff, length, wave, fmt, fmt_size, codec, channels, rate, byte_rate, align, bits, data, size = (
        struct.unpack_from("<4sI4s4sIHHIIHH4sI", wav))
    if (riff, wave, fmt, data, fmt_size, length, size) != (
            b"RIFF", b"WAVE", b"fmt ", b"data", 16, len(wav)-8, len(wav)-44):
        raise ValueError("Invalid WAV framing")
    if (codec, channels, align, bits, byte_rate) != (1, 1, 2, 16, rate*2):
        raise TypeError("Unsupported WAV encoding")
    if not size or size % 2:
        raise ValueError("Misaligned PCM")
    return rate


class VoiceNoteResponse(Contract):
    request_id: UID4
    transcript: Text
    answer: Answer
    citations: Citations
    tts_status: Literal["omitted", "ready", "unavailable"]
    audio_wav_b64: Annotated[str, Field(max_length=1920060)] | None

    @model_validator(mode="after")
    def audio_shape(self):
        if (self.tts_status == "ready") != (self.audio_wav_b64 is not None):
            raise ValueError("Invalid audio state")
        if self.audio_wav_b64 is not None:
            try:
                wav = base64.b64decode(self.audio_wav_b64, validate=True)
                if (len(wav) > 1440044 or pcm_wave_rate(wav) != 24000
                        or base64.b64encode(wav).decode() != self.audio_wav_b64):
                    raise ValueError("Invalid reply WAV")
            except (TypeError, binascii.Error, ValueError) as error:
                raise ValueError("Invalid reply audio") from error
        return self


class ApprovalBinding(Contract):
    approval_id: UID
    job_id: UID
    target_device_id: UID
    approver_device_id: UID
    action_sha256: Hash


class ApprovalRequestCard(ApprovalBinding):
    action: Literal["preview.script"]
    action_summary: Annotated[str, Field(min_length=1, max_length=160)]
    risk_tier: Literal["high"]
    created_at: Time
    expires_at: Time
    state: Literal["pending", "approved", "denied", "expired"]

    @model_validator(mode="after")
    def deadline(self):
        if self.expires_at - self.created_at != timedelta(seconds=60):
            raise ValueError("Invalid deadline")
        return self


class ApprovalDecision(ApprovalBinding):
    decision_id: UID4
    decision: Literal["approve", "deny"]


class DecisionReceipt(Contract):
    decision_id: UID4
    card: ApprovalRequestCard
    decided_at: Time


class PreviewRequest(Contract):
    target_device_id: UID


class ChatAdmission(Contract):
    nonce: UID4
    timestamp: Annotated[int, Field(ge=0, le=999999999999)]
    request: ChatRequest


class Ready(Contract):
    connection_id: UID
    server_time: Time


class ClientError(Contract):
    request_id: UID4 | None
    code: ErrorCode


class Frame(Contract):
    v: Literal[1]


class ChatFrame(Frame):
    type: Literal["chat.request"]
    payload: ChatAdmission


class ReadyFrame(Frame):
    type: Literal["ready"]
    payload: Ready


class ChunkFrame(Frame):
    type: Literal["chat.chunk"]
    payload: ChatStreamChunk


class DevicesFrame(Frame):
    type: Literal["devices.snapshot"]
    payload: DevicePresenceSnapshot


class CardFrame(Frame):
    type: Literal["approval.card"]
    payload: ApprovalRequestCard


class ErrorFrame(Frame):
    type: Literal["error"]
    payload: ClientError


ClientWsFrame = Annotated[ChatFrame | ReadyFrame | ChunkFrame | DevicesFrame | CardFrame | ErrorFrame,
                          Field(discriminator="type")]
MODELS = {model.__name__: model for model in (
    ChatRequest, ChatCitation, ChatStreamChunk, DevicePresenceSnapshot, VoiceNoteResponse,
    ApprovalRequestCard, ApprovalDecision, DecisionReceipt)}
MODELS["ClientWsFrame"] = ClientWsFrame


def decode(model, body):
    def unique(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError("Duplicate JSON key")
            result[key] = value
        return result

    def invalid(value):
        raise ValueError("Invalid JSON constant")

    decoded = json.loads(body, object_pairs_hook=unique, parse_constant=invalid)
    if model is ClientWsFrame and isinstance(decoded, dict) and type(decoded.get("v")) is not int:
        raise ValueError("Invalid envelope version")
    return TypeAdapter(model).validate_json(body)


def schema():
    _, combined = TypeAdapter.json_schemas([(name, "validation", TypeAdapter(model))
                                             for name, model in MODELS.items()])
    combined["$defs"]["ClientWsFrame"] = TypeAdapter(ClientWsFrame).json_schema()
    frame = combined["$defs"]["ClientWsFrame"]
    frame.pop("$defs")
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", **combined}
