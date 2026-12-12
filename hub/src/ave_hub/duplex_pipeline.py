"""Bounded PCM turn detection and generation fencing."""
import asyncio
import re
from collections import deque
from struct import iter_unpack
from time import monotonic

from . import policy
from .auth import Rejected
from .operator_policy import check_surface


class ReplyEnergy:
    """Bounded far-end level reference for rejecting likely speaker echo."""

    def __init__(self, clock=monotonic):
        self.clock = clock
        self.peak = 0
        self.expires = 0

    @staticmethod
    def power(pcm):
        return sum(sample * sample for sample, in iter_unpack("<h", pcm)) * 2 / len(pcm)

    def observe(self, pcm):
        now = self.clock()
        power = self.power(pcm)
        if now >= self.expires or power >= self.peak:
            self.peak = power
            self.expires = now + 0.55

    def permits(self, pcm):
        echo_floor = self.peak * 0.81 if self.clock() < self.expires else 0
        return self.power(pcm) >= max(900 ** 2, echo_floor)

    def clear(self):
        self.peak = self.expires = 0


class SpeechDetector:
    def __init__(self):
        self.preroll = deque(maxlen=10)
        self.capture = None

    def feed(self, frame, *, speech):
        if len(frame) != 640:
            raise ValueError("Expected 20 ms of PCM16 at 16 kHz")
        if self.capture is None:
            self.preroll.append(frame)
            if speech:
                self.capture = list(self.preroll)
                self.preroll.clear()
                return True, None
            return False, None
        self.capture.append(frame)
        if len(self.capture) >= 1000 or not speech:
            pcm = b"".join(self.capture) if len(self.capture) < 1000 else None
            self.capture = None
            return False, pcm
        return False, None


class TurnFence:
    def __init__(self):
        self.epoch = 0
        self.active = False

    def advance(self):
        self.epoch += 1
        self.active = True
        return self.epoch

    def accepts(self, epoch):
        return self.active and epoch == self.epoch

    async def cancel(self, epoch, task=None):
        if not self.accepts(epoch):
            return False
        self.active = False
        if task:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        return True


def checked_transcript(text):
    text = text.strip()
    if not text or len(text) > 512:
        raise Rejected(422, "empty_transcript" if not text else "limit_exceeded")
    policy.check_text(text)
    check_surface(text)
    exact = text.casefold().rstrip(".?!")
    if exact in {"device status", "pending approvals"}:
        return exact
    cloud = re.fullmatch(r"cloud (compare|synthesize) (.+?) versus (.+)", text, re.I)
    if cloud:
        return f"/cloud {cloud[1].lower()} {cloud[2]} || {cloud[3]}"
    return text
