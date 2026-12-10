"""Versioned operator requests and authenticated executor messages."""
import base64
from datetime import timedelta
import re
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from .client import Hash, Time, UID, UID4
from .models import Contract
from .operator_v1 import Alias, Body, JobSubmit, RealApprovalCard, Short, ToolCall

Channel = Literal["sms", "whatsapp", "email"]
Outcome = Literal["applied", "handed_off", "accepted"]


class ContactArgs(Contract):
    query: Short
    channel: Channel


class MessageArgs(Contract):
    channel: Channel
    recipient: Alias
    revision: Hash
    body: Body
    subject: Short | None

    @model_validator(mode="after")
    def subject_for_email(self):
        if (self.subject is not None) != (self.channel == "email"):
            raise ValueError("Subject required only for email")
        return self


class FileArgs(Contract):
    root: Alias
    entry: Alias


class AppArgs(Contract):
    app: Alias


class AccessibilityArgs(AppArgs):
    control: Alias
    operation: Literal["click", "set_text"]
    value: Short | None

    @model_validator(mode="after")
    def text_for_set_text(self):
        if (self.value is not None) != (self.operation == "set_text"):
            raise ValueError("Value required only for set_text")
        return self


class SiteArgs(Contract):
    site: Alias


class NavigateArgs(SiteArgs):
    page: Alias


class ExtractArgs(SiteArgs):
    view: Alias


class BrowserControlArgs(SiteArgs):
    control: Alias


class BrowserFillArgs(BrowserControlArgs):
    value: Short


class ScreenArgs(Contract):
    surface: Alias
    turn: UID4
    provider: Literal["local", "cloud"]
    release: Hash | None

    @model_validator(mode="after")
    def release_for_cloud(self):
        if (self.release is not None) != (self.provider == "cloud"):
            raise ValueError("Release required only for cloud")
        return self


class DesktopArgs(Contract):
    surface: Alias
    control: Alias


class DesktopTypeArgs(DesktopArgs):
    value: Short


class ContactLookup(Contract):
    tool: Literal["contacts.lookup"]
    args: ContactArgs


class MessageSend(Contract):
    tool: Literal["message.send"]
    args: MessageArgs


class FileRead(Contract):
    tool: Literal["file.read"]
    args: FileArgs


class FileList(Contract):
    tool: Literal["file.list"]
    args: FileArgs


class AccessibilityInspectArgs(AppArgs):
    control: Alias


class AccessibilityInspect(Contract):
    tool: Literal["accessibility.inspect"]
    args: AccessibilityInspectArgs


class NotificationList(Contract):
    tool: Literal["notification.list"]
    args: AppArgs


class AccessibilityAction(Contract):
    tool: Literal["accessibility.act"]
    args: AccessibilityArgs


class BrowserTab(Contract):
    tool: Literal["browser.tab"]
    args: Contract


class BrowserNavigate(Contract):
    tool: Literal["browser.navigate"]
    args: NavigateArgs


class BrowserExtract(Contract):
    tool: Literal["browser.extract"]
    args: ExtractArgs


class BrowserClick(Contract):
    tool: Literal["browser.click"]
    args: BrowserControlArgs


class BrowserFill(Contract):
    tool: Literal["browser.fill"]
    args: BrowserFillArgs


class ScreenInspect(Contract):
    tool: Literal["screen.inspect"]
    args: ScreenArgs


class DesktopClick(Contract):
    tool: Literal["desktop.click"]
    args: DesktopArgs


class DesktopType(Contract):
    tool: Literal["desktop.type"]
    args: DesktopTypeArgs


NodeCall = Annotated[
    ContactLookup | MessageSend | FileRead | FileList | AccessibilityInspect | NotificationList | AccessibilityAction | BrowserTab | BrowserNavigate | BrowserExtract | BrowserClick | BrowserFill | ScreenInspect | DesktopClick | DesktopType,
    Field(discriminator="tool"),
]
ToolCallV2 = Annotated[ToolCall | NodeCall, Field(discriminator="tool")]
NODE_TOOLS = frozenset({"contacts.lookup", "message.send", "file.read", "file.list", "notification.list", "accessibility.inspect", "accessibility.act", "browser.tab", "browser.navigate", "browser.extract", "browser.click", "browser.fill", "screen.inspect", "desktop.click", "desktop.type"})
REVIEWED = frozenset({"message.send", "accessibility.act", "browser.click",
                      "browser.fill", "desktop.click", "desktop.type"})
MUTATING = REVIEWED | {"browser.navigate"}


class JobSubmitV2(JobSubmit):
    allowed_steps: Annotated[list[ToolCallV2], Field(min_length=1, max_length=8)]


class RealApprovalV2(RealApprovalCard):
    action: Literal["calendar.update", "email.send", "tasks.complete", "node.run_script",
                    "message.send", "accessibility.act", "browser.click", "browser.fill",
                    "desktop.click", "desktop.type"]
    details: ToolCallV2


class Contact(Contract):
    ref: Alias
    label: Short
    masked: Short
    revision: Hash


class ContactResult(Contract):
    tool: Literal["contacts.lookup"]
    items: Annotated[list[Contact], Field(max_length=10)]


class TreeEntry(Contract):
    ref: Hash
    name: Short
    kind: Literal["directory", "text"]


class FileListResult(Contract):
    tool: Literal["file.list"]
    entries: Annotated[list[TreeEntry], Field(max_length=24)]


class ControlInfo(Contract):
    ref: Alias
    role: Literal["button", "edit", "text"]


class AccessibilityInspectResult(Contract):
    tool: Literal["accessibility.inspect"]
    controls: Annotated[list[ControlInfo], Field(max_length=1)]


class Notification(Contract):
    app: Alias
    category: Alias
    at: Time


class NotificationResult(Contract):
    tool: Literal["notification.list"]
    items: Annotated[list[Notification], Field(max_length=8)]


class TextResult(Contract):
    tool: Literal["file.read", "browser.extract", "screen.inspect"]
    text: Body
    revision: Hash


class TabResult(Contract):
    tool: Literal["browser.tab"]
    site: Alias
    page: Alias
    revision: Hash


class ActionResult(Contract):
    tool: Literal["accessibility.act", "browser.navigate", "browser.click", "browser.fill",
                  "desktop.click", "desktop.type"]
    outcome: Literal["applied"]


class MessageResult(Contract):
    tool: Literal["message.send"]
    outcome: Literal["handed_off", "accepted"]


ToolResult = Annotated[
    ContactResult | FileListResult | AccessibilityInspectResult | NotificationResult | TextResult | TabResult | ActionResult | MessageResult,
    Field(discriminator="tool"),
]


class Hello(Contract):
    device_id: UID
    instance: UID4
    tools: Annotated[list[str], Field(max_length=32)]

    @field_validator("tools")
    @classmethod
    def known_tools(cls, tools):
        if not set(tools) <= NODE_TOOLS or len(set(tools)) != len(tools):
            raise ValueError("Expected unique catalog tool names")
        return tools


class Lookup(Contract):
    effect_id: UID
    digest: Hash


class Result(Lookup):
    status: Literal["ok", "blocked", "unavailable", "unknown"]
    data: ToolResult | None

    @model_validator(mode="after")
    def result_shape(self):
        if (self.status == "ok") != (self.data is not None):
            raise ValueError("Wrong result shape")
        return self


class Receipt(Lookup):
    state: Literal["applied", "absent", "unknown"]
    outcome: Outcome | None

    @model_validator(mode="after")
    def receipt_shape(self):
        if (self.state == "applied") != (self.outcome is not None):
            raise ValueError("Wrong receipt shape")
        return self


class Resolved(Contract):
    target_device_id: UID
    approver_device_id: UID
    resources: dict[Alias, Short]
    registry_digest: Hash


class Dispatch(Lookup):
    job_id: UID
    step_no: Annotated[int, Field(ge=0, le=7)]
    lease_id: UID
    expires_at: Time
    call: NodeCall
    binding: Resolved


class HelloFrame(Contract):
    v: Literal[1]
    type: Literal["hello"]
    payload: Hello


class ResultFrame(Contract):
    v: Literal[1]
    type: Literal["result"]
    payload: Result


class ReceiptFrame(Contract):
    v: Literal[1]
    type: Literal["receipt"]
    payload: Receipt


class DispatchFrame(Contract):
    v: Literal[1]
    type: Literal["dispatch"]
    payload: Dispatch


class LookupFrame(Contract):
    v: Literal[1]
    type: Literal["lookup"]
    payload: Lookup


class ClipboardEnvelope(Contract):
    v: Literal[1]
    id: UID4
    key_id: UID
    src: UID
    dst: UID
    seq: Annotated[int, Field(ge=1, le=2**63 - 1)]
    issued_at: Time
    expires_at: Time
    ciphertext: Annotated[str, Field(min_length=22, max_length=192)]

    @model_validator(mode="after")
    def parcel_shape(self):
        if self.src == self.dst or not timedelta(0) < self.expires_at - self.issued_at <= timedelta(seconds=30):
            raise ValueError("Invalid peer or TTL")
        value = self.ciphertext
        if not re.fullmatch(r"[A-Za-z0-9_-]+", value) or len(value) % 4 == 1:
            raise ValueError("Invalid ciphertext")
        raw = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
        if base64.urlsafe_b64encode(raw).decode().rstrip("=") != value:
            raise ValueError("Noncanonical ciphertext")
        return self
