"""Versioned file deltas and bounded retrieval evidence."""
import hashlib
import json
import re
import unicodedata
from typing import Annotated, Literal
from uuid import UUID

from pydantic import AfterValidator, Field, StringConstraints, model_validator

from .models import Contract, DeviceStatus, Timestamp

PROFILE = "bge384-bm25-en-v1"
DELTA_LIMIT = 16 * 1024**2
SHA = Annotated[str, StringConstraints(pattern=r"^[a-f0-9]{64}$")]
Base = Annotated[int, Field(ge=0, le=2**63-1)]
Seq = Annotated[int, Field(ge=1, le=2**63-1)]
Weight = Annotated[float, Field(ge=-3.402823466e38, le=3.402823466e38)]
Text = Annotated[str, StringConstraints(min_length=1, max_length=512)]


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def path_key(path: str) -> str:
    parts = path.split("/")
    if (not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", parts[0])
            or len(path.encode("utf-8")) > 1024 or unicodedata.normalize("NFC", path) != path):
        raise ValueError("Invalid path")
    for part in parts:
        if (not part or part.endswith((".", " ")) or any(
                c in '\\:<>|?*"' or unicodedata.category(c) == "Cc" for c in part)
                or re.fullmatch(r"(CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(\..*)?", part, re.I)):
            raise ValueError("Invalid path component")
    return path


def file_path(path: str) -> str:
    if "/" not in path:
        raise ValueError("Required file path")
    return path_key(path)


PathKey = Annotated[str, AfterValidator(path_key)]
FilePath = Annotated[str, AfterValidator(file_path)]


def load_object(body):
    def pairs(entries):
        result = {}
        for key, value in entries:
            if key in result:
                raise ValueError("Duplicate key")
            result[key] = value
        return result

    value = json.loads(body, object_pairs_hook=pairs)
    if not isinstance(value, dict):
        raise ValueError("Expected object")
    return value


class SparseWeights(Contract):
    indices: Annotated[list[Annotated[int, Field(ge=0, lt=2**32)]], Field(max_length=1024)]
    values: Annotated[list[Weight], Field(max_length=1024)]

    @model_validator(mode="after")
    def ordered(self):
        if (self.indices != sorted(set(self.indices)) or len(self.indices) != len(self.values)
                or any(value <= 0 for value in self.values)):
            raise ValueError("Invalid sparse weights")
        return self


class ChunkUpsert(Contract):
    device_id: UUID
    chunk_sha256: SHA
    text: Text
    dense: Annotated[list[Weight], Field(min_length=384, max_length=384)]
    bm25: SparseWeights

    @model_validator(mode="after")
    def content(self):
        if digest(self.text.encode()) != self.chunk_sha256 or not any(self.dense):
            raise ValueError("Invalid chunk")
        return self


class FileTombstone(Contract):
    device_id: UUID
    path: FilePath
    file_sha256: SHA


class SyncDeltaBatch(Contract):
    kind: Literal["delta"]
    device_id: UUID
    seq: Seq
    base_seq: Base
    path: FilePath
    profile: Literal["bge384-bm25-en-v1"]
    file_sha256: SHA
    modified_at: Timestamp
    manifest: Annotated[list[SHA], Field(max_length=512)]
    chunks: Annotated[list[ChunkUpsert], Field(max_length=512)]
    tombstone: FileTombstone | None

    @model_validator(mode="after")
    def unique_chunks(self):
        if len({chunk.chunk_sha256 for chunk in self.chunks}) != len(self.chunks):
            raise ValueError("Duplicate chunk")
        return self


class SyncDeltaProbe(Contract):
    kind: Literal["probe"]
    device_id: UUID
    seq: Seq
    body_sha256: SHA


class SyncDeltaAck(Contract):
    device_id: UUID
    seq: Seq
    body_sha256: SHA
    state: Literal["missing", "queued", "applied"]
    synced_at: Timestamp | None

    @model_validator(mode="after")
    def publication_time(self):
        if (self.state == "applied") != (self.synced_at is not None):
            raise ValueError("Invalid publication time")
        return self


class KnowledgeSearchRequest(Contract):
    query: Text
    limit: Annotated[int, Field(ge=1, le=50)] = 10
    device_id: UUID | None = None
    path_prefix: PathKey | None = None
    modified_from: Timestamp | None = None
    modified_before: Timestamp | None = None

    @model_validator(mode="after")
    def filters(self):
        if not self.query.strip() or (self.modified_from and self.modified_before
                                      and self.modified_from >= self.modified_before):
            raise ValueError("Invalid search")
        return self


class KnowledgeHit(Contract):
    point_id: UUID
    device_id: UUID
    path: FilePath
    revision: Seq
    file_sha256: SHA
    chunk_sha256: SHA
    chunk_index: Annotated[int, Field(ge=0, lt=512)]
    text: Text
    modified_at: Timestamp
    synced_at: Timestamp
    source_status: DeviceStatus
    profile: Literal["bge384-bm25-en-v1"]
    score: Weight


class KnowledgeSearchResponse(Contract):
    hits: Annotated[list[KnowledgeHit], Field(max_length=50)]
