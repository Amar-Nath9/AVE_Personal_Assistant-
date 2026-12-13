import asyncio
from types import SimpleNamespace

import pytest

from ave_hub.duplex_pipeline import SpeechDetector, TurnFence


def test_detector_keeps_preroll_and_endpoints_once():
    detector = SpeechDetector()
    quiet = b"\0" * 640
    speech = b"\xff\x3f" * 320
    for _ in range(10):
        assert detector.feed(quiet, speech=False) == (False, None)
    assert detector.feed(speech, speech=True) == (True, None)
    for _ in range(24):
        assert detector.feed(quiet, speech=True) == (False, None)
    started, pcm = detector.feed(quiet, speech=False)
    assert not started
    assert pcm == quiet * 9 + speech + quiet * 25
    assert detector.feed(quiet, speech=False) == (False, None)


async def test_interrupt_fences_old_generation_before_cleanup():
    fence = TurnFence()
    epoch = fence.advance()
    stopped = asyncio.Event()

    async def generate():
        try:
            await asyncio.Future()
        finally:
            assert not fence.accepts(epoch)
            stopped.set()

    task = asyncio.create_task(generate())
    await asyncio.sleep(0)
    assert await fence.cancel(epoch, task)
    assert stopped.is_set()
    assert not await fence.cancel(epoch, task)
    assert fence.accepts(fence.advance())


async def test_reply_synthesizes_before_publishing_to_phone(monkeypatch):
    from ave_hub import duplex_worker

    call = duplex_worker.Call(None, None, None, "session", None)
    turn = duplex_worker.Turn("turn", 1)
    call.output.put_nowait(("hello", None))
    seen = []

    async def synthesize(settings, operation, text):
        seen.append(("synthesize", operation))
        assert turn.sid is None
        raise OSError("Test synthesizer unavailable")

    class FakeSource:
        def __init__(self, *args, **kwargs):
            seen.append(("source", None))

    call.rtc = SimpleNamespace(AudioSource=FakeSource)
    monkeypatch.setattr(duplex_worker, "infer", synthesize)
    with pytest.raises(OSError, match="Test synthesizer unavailable"):
        await call.play(turn)
    assert seen == [("synthesize", "tts")]


def test_capture_requires_confirmed_speech_even_for_loud_noise():
    detector = SpeechDetector()
    loud_noise = b"\xff\x3f" * 320
    for _ in range(20):
        assert detector.feed(loud_noise, speech=False) == (False, None)
    assert detector.feed(loud_noise, speech=True) == (True, None)
    started, pcm = detector.feed(bytes(640), speech=False)
    assert not started
    assert pcm is not None and pcm.endswith(bytes(640))


async def test_speech_before_first_audio_does_not_starve_pending_reply():
    from unittest.mock import AsyncMock

    from ave_hub.duplex_worker import Call, Turn

    call = Call(None, None, None, "session", None)
    original = Turn("original", call.fence.advance(), started=1)
    call.turn = original
    call.send = AsyncMock()
    call._interrupt = AsyncMock()
    call.reply = AsyncMock()
    frame = b"\xff\x3f" * 320

    for _ in range(3):
        await call.process_pcm(frame, speech=True)
    await call.process_pcm(frame, speech=False)
    assert call.turn is original
    call._interrupt.assert_not_awaited()
    call.reply.assert_not_awaited()

    original.first = True
    for _ in range(3):
        await call.process_pcm(frame, speech=True)
    await call.process_pcm(frame, speech=False)
    call._interrupt.assert_awaited_once_with(original, True, "interrupted")
    assert call.turn is not original
    await call.answer
    call.reply.assert_awaited_once()


@pytest.mark.parametrize("kind, metric", [
    ("first_audio", "client.first_audio"),
    ("local_mute", "client.mute"),
])
async def test_phone_timing_reaches_the_hub_without_closing_the_call(kind, metric):
    import json
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from ave_hub.duplex_pipe import Pipe
    from ave_hub.duplex_worker import Call, TOPIC, Turn

    sid, turn = str(uuid4()), str(uuid4())
    reader = asyncio.StreamReader()
    pipe = Pipe(None, SimpleNamespace(write=reader.feed_data, drain=AsyncMock()))
    call = Call(None, None, pipe, sid, None)
    call.turn = Turn(turn, call.fence.advance())
    frame = {"v": 1, "session_id": sid, "seq": 1, "turn": turn, "epoch": 1,
             "type": "timing", "payload": {"kind": kind, "ms": 120}}
    packet = SimpleNamespace(topic=TOPIC, participant=SimpleNamespace(identity=f"c-{sid}"),
                             data=json.dumps(frame).encode())

    await call.phone_frame(packet)

    assert await Pipe(reader, None).read() == ("timing", {"kind": metric, "ms": 120})
    assert call.fence.accepts(1) and not call.closed.is_set()


def test_reply_reference_rejects_echo_and_expires():
    from struct import pack

    from ave_hub.duplex_pipeline import ReplyEnergy

    tick = 0
    energy = ReplyEnergy(clock=lambda: tick)
    energy.observe(pack("<h", 4000) * 480)
    echo = pack("<h", 3000) * 320
    user = pack("<h", 5500) * 320
    room_noise = pack("<h", 1000) * 320

    assert not energy.permits(echo)
    assert energy.permits(user)
    tick = 0.35
    assert not energy.permits(echo)
    energy.clear()
    assert energy.permits(echo)
    energy.observe(pack("<h", 4000) * 480)
    tick = 0.91
    assert energy.permits(echo)
    assert not energy.permits(room_noise)
    energy.observe(pack("<h", 1400) * 480)
    assert not energy.permits(pack("<h", 1500) * 320)
    assert energy.permits(pack("<h", 3000) * 320)



async def test_empty_transcription_returns_to_listening_without_a_hub_query(monkeypatch):
    from unittest.mock import AsyncMock

    from ave_hub import duplex_worker

    pipe = SimpleNamespace(send=AsyncMock())
    call = duplex_worker.Call(None, None, pipe, "session", None)
    turn = duplex_worker.Turn("turn", call.fence.advance())
    call.send = AsyncMock()
    monkeypatch.setattr(duplex_worker, "infer", AsyncMock(return_value=b""))

    await call.reply(turn, bytes(640))

    pipe.send.assert_not_awaited()
    call.send.assert_awaited_once_with("end", turn, reason="complete")
    assert turn.terminal



def test_worker_rejects_a_louder_delayed_copy_of_the_reply():
    from struct import pack

    from ave_hub.duplex_pipeline import ReplyEnergy

    samples = [((i * 19 + i * i) % 37 - 18) * 180 for i in range(40)]
    pcm = lambda values, stride: b"".join(pack("<h", s) * stride for s in values)
    energy = ReplyEnergy(clock=lambda: 0)
    energy.observe(pcm(samples, 12))
    energy.observe(pcm([0] * 40, 12))

    assert not energy.permits(pcm([2 * s for s in samples], 8))
    assert energy.permits(pcm([4000 if i % 2 else -4000 for i in range(40)], 8))



def test_live_reply_pcm_is_attenuated_without_altering_the_sample_count():
    from struct import pack, unpack

    from ave_hub.duplex_pipeline import live_reply_pcm

    pcm = pack("<4h", 0, 20000, -20000, 32767)
    attenuated = live_reply_pcm(pcm)
    assert len(attenuated) == len(pcm)
    assert unpack("<4h", attenuated) == (0, 8400, -8400, 13762)



async def test_playing_reply_waits_for_phone_confirmation_and_keeps_barge_in_pcm():
    import json
    from struct import pack
    from unittest.mock import AsyncMock
    from uuid import uuid4

    from ave_hub.duplex_worker import Call, TOPIC, Turn

    sid = str(uuid4())
    pipe = SimpleNamespace(send=AsyncMock())
    call = Call(None, None, pipe, sid, None)
    old = Turn(str(uuid4()), call.fence.advance(), started=1, first=True, submitted=True)
    call.turn = old
    call.send = AsyncMock()
    call.reply = AsyncMock()
    call.reply_energy.observe(pack("<h", 1400) * 480)
    phrase = pack("<h", 5500) * 320
    for _ in range(3):
        await call.process_pcm(phrase, speech=True)
    assert call.turn is old and call.fence.accepts(old.epoch)

    interrupt = {"v": 1, "session_id": sid, "seq": 1, "turn": old.id, "epoch": old.epoch,
                 "type": "interrupt", "payload": {}}
    await call.phone_frame(SimpleNamespace(topic=TOPIC, participant=SimpleNamespace(identity=f"c-{sid}"),
                                           data=json.dumps(interrupt).encode()))
    assert old.terminal and call.turn is not old
    await call.process_pcm(bytes(640), speech=False)
    await call.answer
    call.reply.assert_awaited_once()
    assert phrase in call.reply.await_args.args[1]



def test_steady_background_raises_idle_threshold_without_losing_near_speech():
    from struct import pack

    from ave_hub.duplex_pipeline import ReplyEnergy

    energy = ReplyEnergy(clock=lambda: 0)
    for _ in range(60):
        energy.observe_noise(pack("<h", 1200) * 320)
    assert not energy.permits(pack("<h", 1500) * 320)
    assert energy.permits(pack("<h", 3200) * 320)
