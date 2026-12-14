"""Closed approval notification snapshot contract."""

from typing import Annotated, Literal

from pydantic import Field, UUID4

from .models import Contract, Timestamp


class PendingAlert(Contract):
    approval_id: UUID4
    expires_at: Timestamp


class ApprovalSnapshot(Contract):
    v: Literal[1] = 1
    seq: Annotated[int, Field(ge=1)]
    server_time: Timestamp
    pending: Annotated[list[PendingAlert], Field(max_length=64)]
