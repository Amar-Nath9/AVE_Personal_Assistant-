"""Strict duplex call contracts shared by the Hub and Flutter."""
import json
import re
from typing import Annotated, Literal
from urllib.parse import urlsplit

from pydantic import Field, TypeAdapter, field_validator, model_validator

from .client import Hash, Time, UID4, decode
from .models import Contract

Sequence = Annotated[int, Field(ge=1, le=2147483647)]
Epoch = Annotated[int, Field(ge=0, le=2147483647)]
Room = Annotated[str, Field(pattern=r"^ave-v-[0-9a-f-]{36}$")]
Track = Annotated[str, Field(min_length=1, max_length=128)]
Provider = Literal["openai", "anthropic"]
Reason = Literal["complete", "interrupted", "denied", "error"]


def private_media_origin(value):
    parsed = urlsplit(value)
    if (parsed.scheme != "wss" or parsed.netloc != parsed.hostname
            or not re.fullmatch(r"[a-z0-9-]+\.[a-z0-9-]+\.ts\.net", parsed.hostname or "")
            or value != f"wss://{parsed.hostname}"):
        raise ValueError("Invalid private media origin")
    return value


class VoiceOpen(Contract):
    v: Literal[1]
    request_id: UID4


class VoiceGrant(Contract):
    v: Literal[1]
    session_id: UID4
    room: Room
    wss_url: str
    token: Annotated[str, Field(min_length=1, max_length=2048)]
    join_expires_at: Time
    session_expires_at: Time

    _private = field_validator("wss_url")(private_media_origin)

    @model_validator(mode="after")
    def bound_to_session(self):
        if self.room != f"ave-v-{self.session_id}" or self.join_expires_at > self.session_expires_at:
            raise ValueError("Invalid room grant")
        return self


class VoiceRelease(Contract):
    turn: UID4
    digest: Hash
    provider: Provider
    origin: Annotated[str, Field(pattern=r"^https://[a-zA-Z0-9.-]+(?::[0-9]+)?$", max_length=254)]


class Empty(Contract):
    pass


class Transcript(Contract):
    text: Annotated[str, Field(min_length=1, max_length=2048)]


class TrackBinding(Contract):
    track_sid: Track


class End(Contract):
    reason: Reason


class Timing(Contract):
    kind: Literal["first_audio", "local_mute"]
    ms: Annotated[int, Field(ge=0, le=60000)]


Passage = Annotated[str, Field(min_length=1, max_length=1024)]


class Offer(Contract):
    passages: tuple[Passage, Passage]
    digest: Hash
    provider: Provider
    origin: Annotated[str, Field(pattern=r"^https://[a-zA-Z0-9.-]+(?::[0-9]+)?$", max_length=254)]

    @field_validator("passages")
    @classmethod
    def size(cls, passages):
        if any(len(item.encode()) > 1024 for item in passages):
            raise ValueError("Passage exceeds UTF-8 limit")
        return passages


class Envelope(Contract):
    v: Literal[1]
    session_id: UID4
    seq: Sequence
    turn: UID4 | None
    epoch: Epoch

    @model_validator(mode="after")
    def ordering(self):
        initial = self.turn is None
        if initial != (self.epoch == 0) or initial != (self.type == "ready"):
            raise ValueError("Invalid epoch")
        return self


class ReadyFrame(Envelope):
    type: Literal["ready"]
    payload: Empty


class ListeningFrame(Envelope):
    type: Literal["listening"]
    payload: Empty


class InterruptFrame(Envelope):
    type: Literal["interrupt"]
    payload: Empty


class PlayedFrame(Envelope):
    type: Literal["played"]
    payload: TrackBinding


class TimingFrame(Envelope):
    type: Literal["timing"]
    payload: Timing


class TranscriptFrame(Envelope):
    type: Literal["transcript"]
    payload: Transcript


class AnswerFrame(Envelope):
    type: Literal["answer"]
    payload: TrackBinding


class EndFrame(Envelope):
    type: Literal["end"]
    payload: End


class ReleaseFrame(Envelope):
    type: Literal["release_offer"]
    payload: Offer


class DraftFrame(Envelope):
    type: Literal["job_draft_ready"]
    payload: Empty


VoiceFrame = Annotated[
    ReadyFrame | ListeningFrame | InterruptFrame | PlayedFrame | TimingFrame
    | TranscriptFrame | AnswerFrame | EndFrame | ReleaseFrame | DraftFrame,
    Field(discriminator="type"),
]
MODELS = {"VoiceOpen": VoiceOpen, "VoiceGrant": VoiceGrant,
          "VoiceRelease": VoiceRelease, "VoiceFrame": VoiceFrame}


def parse_wire(model, body):
    if len(body) > (4096 if model is VoiceFrame else 8192):
        raise ValueError("Duplex frame too large")
    raw = body.decode("utf-8")
    value = json.loads(raw)
    if isinstance(value, dict) and ("v" in value) and type(value["v"]) is not int:
        raise ValueError("Invalid duplex version")
    return decode(model, raw)


def schema():
    roots, combined = TypeAdapter.json_schemas([
        (name, "validation", TypeAdapter(model)) for name, model in MODELS.items()
    ])
    combined["$defs"]["VoiceFrame"] = roots[("VoiceFrame", "validation")]
    return {"$schema": "https://json-schema.org/draft/2020-12/schema", **combined}
