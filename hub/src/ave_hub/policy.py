"""Deterministic checks shared by admission, dispatch and grant verification."""
import re
import unicodedata

from ave_shared.operator_v1 import PolicyView
from ave_shared.operator_v2 import REVIEWED
from .auth import Rejected
from .privacy import SECRET

DEFAULT = PolicyView(action_mode="STRICT", privacy_mode="STRICT", version=0)
WRITES = frozenset({"calendar.update", "email.send", "tasks.complete", "node.run_script"})
DENY = re.compile(
    r"(?i)\b(?:bank(?:ing|s)?|bankaccount|netbanking|upi|payments?|pay|payouts?|paytm|phonepe|gpay|withdraw(?:al)?|deposits?|"
    r"wire\s+transfer|remittances?|beneficiar(?:y|ies)|"
    r"money\s+transfer|transfer\s+(?:money|funds)|broker(?:s|age)?|trading|"
    r"trade\s+(?:stocks?|shares?|securities)|credentials?|seed\s+phrase|"
    r"private\s+keys?|session\s+cookies?|bearer\s+tokens?|"
    r"credit\s+cards?|ibans?)\b"
)
AMBIGUOUS = re.compile(r"%[0-9a-fA-F]{2}|[\u200b-\u200f\u202a-\u202e\u2060-\u206f]")
FINANCIAL_ID = re.compile(r"(?i)\b(?:\d[ -]?){13,19}\b|\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b|\b[A-Z]{5}\d{4}[A-Z]\b")


def check_text(value):
    normalized = unicodedata.normalize("NFKC", value).casefold()
    if (DENY.search(normalized) or AMBIGUOUS.search(normalized)
            or SECRET.search(normalized) or FINANCIAL_ID.search(normalized)):
        raise Rejected(403, "policy_blocked")


def require_review(policy, tool):
    return tool in REVIEWED or (tool in WRITES and (tool != "tasks.complete" or policy.action_mode == "STRICT"))


async def current(conn, owner, *, lock=False):
    if lock:
        await conn.execute("""
            INSERT INTO policy_mode VALUES($1,'STRICT','STRICT',0) ON CONFLICT DO NOTHING
        """, owner)
    suffix = " FOR UPDATE" if lock else ""
    row = await conn.fetchrow("SELECT action_mode, privacy_mode, version FROM policy_mode WHERE owner_login=$1" + suffix, owner)
    return PolicyView(**dict(row)) if row else DEFAULT


def gate(policy, intent, call, binding):
    check_text(intent)
    for value in call.args.model_dump(mode="json", by_alias=True).values():
        if isinstance(value, str):
            check_text(value)
            if "://" in value:
                raise Rejected(403, "policy_blocked")
    if binding is None:
        raise Rejected(403, "policy_blocked")
    check_text(binding.origin)
    if binding.visibility == "external" and policy.privacy_mode == "STRICT":
        raise Rejected(403, "policy_blocked")
    resources = binding.resolve(call)
    for value in resources.values():
        check_text(value)
    return resources
