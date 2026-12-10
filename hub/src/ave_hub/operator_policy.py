"""Resolve owner-provisioned node bindings and enforce deterministic policy."""
import os
from pathlib import Path
import re
import unicodedata

from pydantic import Field
from typing import Annotated, Literal

from ave_shared.client import Hash, UID, decode
from ave_shared.models import Contract
from ave_shared.operator_v1 import Alias, EmailSendArgs, EmailSendCall, Short
from ave_shared.operator_v2 import NODE_TOOLS
from . import policy
from .app_mcp import digest, secret_file
from .auth import Rejected

PROTECTED = re.compile(r"bank|checkout|payment|credential|password|brokerage|trading|finance|login|oauth|upi", re.I)


def check_surface(value):
    policy.check_text(value)
    if PROTECTED.search(unicodedata.normalize("NFKC", value)) or "%" in value:
        raise Rejected(403, "policy_blocked")


class Binding(Contract):
    target: UID
    tool: str
    key: Alias
    resources: dict[Alias, Short]
    revision: Hash
    visibility: Literal["local", "external"] = "local"
    trusted_messages: Annotated[list[Hash], Field(max_length=128)]


def email_connector_call(call):
    if call.tool != "message.send" or call.args.channel != "email":
        return None
    return EmailSendCall(tool="email.send", args=EmailSendArgs(to=call.args.recipient,
                         subject=call.args.subject, text=call.args.body))


class NodeRegistry:
    def __init__(self, bindings=()):
        self.bindings = {}
        for entry in bindings:
            key = entry.target, entry.tool, entry.key
            if key in self.bindings or entry.tool not in NODE_TOOLS | {"email.send"}:
                raise ValueError("Invalid operator binding")
            self.bindings[key] = entry

    @classmethod
    def load(cls, root):
        name = os.getenv("AVE_NODE_REGISTRY_FILE")
        if not name:
            return cls()
        path = secret_file(Path(root), name)
        if path.stat().st_size > 256 * 1024:
            raise ValueError("Node registry too large")
        return cls(decode(list[Binding], path.read_bytes()))

    def tools(self, device):
        return {tool for target, tool, _ in self.bindings if target == device}

    def allow_message(self, mode, target, tool, alias, channel, recipient, subject, body):
        allowance = self.bindings.get((target, tool, alias))
        exact = digest({"target": str(target), "channel": channel, "recipient": recipient,
                        "subject": subject, "body": body})
        if mode.action_mode == "TRUSTED_AUTO" and (allowance is None or exact not in allowance.trusted_messages):
            raise Rejected(403, "policy_blocked")

    def entry(self, mode, intent, target, call):
        policy.check_text(intent)
        args = call.args.model_dump(mode="json")
        key = next((args[key] for key in ("recipient", "root", "app", "site", "surface", "channel")
                    if key in args), "default")
        binding = self.bindings.get((target, call.tool, key))
        if binding is None or (binding.visibility == "external" and mode.privacy_mode == "STRICT"):
            raise Rejected(403, "policy_blocked")
        for value in [*args.values(), *binding.resources.values()]:
            if isinstance(value, str):
                check_surface(value)
        if call.tool == "screen.inspect" and call.args.provider == "cloud" and mode.privacy_mode != "ALLOW_CLOUD":
            raise Rejected(403, "policy_blocked")
        if call.tool == "message.send":
            destination = binding.resources.get("destination", "")
            valid = (re.fullmatch(r"[A-Za-z0-9._+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", destination)
                     if call.args.channel == "email" else re.fullmatch(r"\+[1-9][0-9]{7,14}", destination))
            if call.args.revision != binding.revision or binding.resources.get("channel") != call.args.channel or not valid:
                raise Rejected(403, "policy_blocked")
            self.allow_message(mode, target, call.tool, call.args.recipient, call.args.channel,
                               destination, call.args.subject, call.args.body)
        return {"call": call.model_dump(mode="json"), "resolved_resources": binding.resources,
                "registry_digest": digest(binding.model_dump(mode="json"))}
