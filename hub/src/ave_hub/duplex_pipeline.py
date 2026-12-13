"""Bounded PCM turn detection and generation fencing."""
import asyncio
import re
from collections import deque
from struct import iter_unpack, pack
from time import monotonic

from . import policy
from .auth import Rejected
from .operator_policy import check_surface


def live_reply_pcm(pcm):
    """Attenuate live replies before the handset can feed them back into its mic."""
    samples = (round(sample * 0.42) for sample, in iter_unpack("<h", pcm))
    return pack(f"<{len(pcm) // 2}h", *samples)


class ReplyEnergy:
    """Bounded far-end level reference for rejecting likely speaker echo."""

    def __init__(self, clock=monotonic):
        self.clock = clock
        self.peak = 0
        self.expires = 0
        self.reference = deque(maxlen=1100)
        self.noise_power = 0.0

    @staticmethod
    def power(pcm):
        return sum(sample * sample for sample, in iter_unpack("<h", pcm)) * 2 / len(pcm)

    @staticmethod
    def reduce(pcm, stride):
        values = [sample for sample, in iter_unpack("<h", pcm)]
        return [sum(values[i:i + stride]) / stride for i in range(0, len(values) - stride + 1, stride)]

    def observe(self, pcm):
        now = self.clock()
        if now >= self.expires:
            self.reference.clear()
        self.reference.extend(self.reduce(pcm, 12))
        power = self.power(pcm)
        if now >= self.expires or power >= self.peak:
            self.peak = power
            self.expires = now + 0.55

    @property
    def active(self):
        return self.clock() < self.expires

    def observe_noise(self, pcm):
        if not self.active:
            room_power = min(self.power(pcm), 2200 ** 2)
            self.noise_power += 0.04 * (room_power - self.noise_power)

    def permits(self, pcm):
        active = self.active
        minimum = 1800 ** 2 if active else 1100 ** 2
        echo_floor = self.peak * 0.81 if active else 0
        if self.power(pcm) < max(minimum, echo_floor, self.noise_power * 3):
            return False
        return not active or not self.matches_reply(pcm)

    def matches_reply(self, pcm):
        mic = self.reduce(pcm, 8)
        if not mic or len(self.reference) < len(mic):
            return False
        mean = sum(mic) / len(mic)
        centered = [sample - mean for sample in mic]
        mic_power = sum(sample * sample for sample in centered)
        if not mic_power:
            return False
        reply = tuple(self.reference)
        width = len(centered)
        for offset in range(0, len(reply) - width + 1, 2):
            window = reply[offset:offset + width]
            power = sum(sample * sample for sample in window) - sum(window) ** 2 / width
            if power <= 0:
                continue
            overlap = sum(a * b for a, b in zip(centered, window))
            if overlap ** 2 >= 0.55 * power * mic_power:
                return True
        return False

    def clear(self):
        self.peak = self.expires = 0
        self.reference.clear()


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
