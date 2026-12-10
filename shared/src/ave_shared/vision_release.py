"""Canonical reconstruction and one-use source-side approval for cloud vision."""
from dataclasses import dataclass
from datetime import datetime, timedelta
import hashlib
from io import BytesIO
import json
import re
from typing import Annotated
import unicodedata
from uuid import UUID

from pydantic import Field

from .client import Time
from .models import Contract

PROTECTED_TEXT = re.compile(r"password|api.?key|private key|secret|otp|passcode|credential|bearer|https?://|@|[0-9]{4,}", re.I)


class CloudImage(Contract):
    released_at: Time
    lines: Annotated[list[str], Field(min_length=1, max_length=8)]


def render(lines):
    from PIL import Image, ImageDraw, ImageFont

    if (not 1 <= len(lines) <= 8 or any(not isinstance(line, str) or not 1 <= len(line) <= 80
            or not re.fullmatch(r"[ -~]+", line) or PROTECTED_TEXT.search(line) for line in lines)):
        raise ValueError("Unsupported or sensitive vision layout")
    out = BytesIO()
    with Image.new("L", (640, 30 + len(lines) * 24), "white") as raster:
        draw = ImageDraw.Draw(raster)
        font = ImageFont.load_default()
        for index, line in enumerate(lines):
            draw.text((12, 14 + 24 * index), line, fill="black", font=font)
        raster.save(out, "PNG", compress_level=0)
    return out.getvalue()


def release_digest(turn, device, provider, png):
    value = {"turn": str(turn), "target": str(device), "provider_id": provider,
             "image_sha256": hashlib.sha256(png).hexdigest()}
    return hashlib.sha256(json.dumps(value, separators=(",", ":"), sort_keys=True).encode()).hexdigest()


def provider_id(provider, url, model):
    return hashlib.sha256(json.dumps([provider, url, model], separators=(",", ":")).encode()).hexdigest()


@dataclass
class Release:
    turn: UUID
    device: UUID
    provider: str
    lines: list[str]
    timestamp: datetime
    used: bool = False

    def consume(self, turn, device, provider, digest, now):
        if (self.used or (turn, device, provider) != (self.turn, self.device, self.provider)
                or not self.timestamp <= now < self.timestamp + timedelta(seconds=60)
                or release_digest(turn, device, provider, render(self.lines)) != digest):
            raise ValueError("Missing or expired source release")
        self.used = True
        return list(self.lines)


def scrub_lines(lines, detect):
    sanitized = []
    for line in lines:
        text = unicodedata.normalize("NFC", line).strip()
        if not re.fullmatch(r"[ -~]{1,80}", text):
            raise ValueError("Unrecognized text layout")
        sanitized.append("[redacted]" if PROTECTED_TEXT.search(text) or detect(text) else text)
    render(sanitized)
    return sanitized
