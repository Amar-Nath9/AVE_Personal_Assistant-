"""Local speech worker with per-answer LiveKit publications."""
import asyncio
from contextlib import AsyncExitStack
from dataclasses import dataclass
from io import BytesIO
import json
import os
from pathlib import Path
from time import monotonic, time
from types import SimpleNamespace
from uuid import uuid4
import wave

from opentelemetry import context

from ave_shared.client import uuid4_value
from ave_shared.duplex import VoiceFrame, parse_wire
from .duplex_pipe import Pipe, SOCKET
from .duplex_pipeline import ReplyEnergy, SpeechDetector, TurnFence, live_reply_pcm
from .telemetry import configure, instrument
from .warm_speech import WarmSpeech

TOPIC = "ave.duplex.v1"
INTERNAL_WSS = "ws://voice-sfu:7880"


async def infer(settings, operation, payload):
    return await settings.speech[operation].infer(payload)


def wav_for(pcm):
    output = BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setparams((1, 2, 16000, 0, "NONE", "not compressed"))
        wav.writeframes(pcm)
    return output.getvalue()


@dataclass(slots=True)
class Turn:
    id: str
    epoch: int
    started: float = 0.0
    first: bool = False
    submitted: bool = False
    sid: str | None = None
    terminal: bool = False
    played: asyncio.Event | None = None


class Call:
    def __init__(self, rtc, room, pipe, sid, settings):
        self.rtc, self.room, self.pipe, self.sid, self.settings = rtc, room, pipe, sid, settings
        self.caller = f"c-{sid}"
        self.send_seq = self.receive_seq = 0
        self.fence = TurnFence()
        self.detector = SpeechDetector()
        self.reply_energy = ReplyEnergy()
        self.speech_frames = 0
        self.turn = None
        self.capture = None
        self.answer = None
        self.source = None
        self.output = asyncio.Queue(16)
        self.closed = asyncio.Event()
        self.ready = asyncio.Event()
        self.controls = asyncio.Queue(32)
        self.send_lock = asyncio.Lock()
        self.cutoff = asyncio.Lock()
        self.cancellations = {}

    async def send(self, kind, turn=None, **payload):
        async with self.send_lock:
            self.send_seq += 1
            frame = {"v": 1, "session_id": self.sid, "seq": self.send_seq, "type": kind,
                     "turn": turn.id if turn else None, "epoch": turn.epoch if turn else 0,
                     "payload": payload}
            data = json.dumps(frame, ensure_ascii=False, separators=(",", ":")).encode()
            parse_wire(VoiceFrame, data)
            async with asyncio.timeout(2):
                await self.room.local_participant.publish_data(data, reliable=True, topic=TOPIC,
                                                               destination_identities=[self.caller])

    def enqueue(self, kind, value):
        try:
            self.controls.put_nowait((kind, value))
        except asyncio.QueueFull:
            self.closed.set()

    def register(self):
        self.room.on("participant_active", lambda p: self.enqueue("joined", p))
        self.room.on("track_subscribed", lambda t, p, owner: self.enqueue("subscribed", (t, p, owner)))
        self.room.on("data_received", lambda packet: self.enqueue("data", packet))
        self.room.on("participant_disconnected", lambda _: self.closed.set())
        self.room.on("reconnecting", self.closed.set)
        self.room.on("disconnected", lambda *_: self.closed.set())

    async def room_events(self):
        while True:
            kind, value = await self.controls.get()
            if kind == "joined":
                if value.identity != self.caller:
                    raise ValueError("Unexpected participant")
                if not self.ready.is_set():
                    await self.send("ready")
                    self.ready.set()
            elif kind == "subscribed":
                track, publication, owner = value
                if (self.capture is not None or owner.identity != self.caller
                        or publication.source != self.rtc.TrackSource.SOURCE_MICROPHONE
                        or track.kind != self.rtc.TrackKind.KIND_AUDIO):
                    raise ValueError("Unexpected media publication")
                self.capture = asyncio.create_task(self.capture_when_ready(track))
                self.capture.add_done_callback(lambda _: self.closed.set())
            else:
                await self.phone_frame(value)

    async def phone_frame(self, packet):
        if packet.topic != TOPIC or packet.participant is None or packet.participant.identity != self.caller:
            return
        frame = parse_wire(VoiceFrame, packet.data)
        if str(frame.session_id) != self.sid or frame.seq <= self.receive_seq:
            return
        if frame.seq != self.receive_seq + 1:
            raise ValueError("Voice control sequence gap")
        self.receive_seq = frame.seq
        turn = self.turn
        if turn is None or frame.epoch != turn.epoch or str(frame.turn) != turn.id:
            return
        if frame.type == "interrupt":
            async with self.cutoff:
                if self.turn is turn and not turn.terminal:
                    self.reply_energy.clear()
                    await self._interrupt(turn, True, "interrupted")
                    if self.detector.capture is not None:
                        await self.begin_turn()
        elif frame.type == "played" and turn.played and frame.payload.track_sid == turn.sid:
            turn.played.set()
        elif frame.type == "timing":
            name = "client.first_audio" if frame.payload.kind == "first_audio" else "client.mute"
            await self.pipe.send("timing", kind=name, ms=frame.payload.ms)
        elif frame.type != "played":
            raise ValueError("Invalid phone control")

    async def terminal(self, turn, reason, *, outcome=None):
        if turn.terminal:
            return
        turn.terminal = True
        if turn.started:
            instrument.voice("turn.duration", monotonic() - turn.started)
        instrument.terminals.add(1, {"outcome": outcome or reason})
        await self.send("end", turn, reason=reason)

    async def interrupt(self, turn, notify=False, reason="interrupted"):
        async with self.cutoff:
            await self._interrupt(turn, notify, reason)

    async def _interrupt(self, turn, notify, reason):
        if turn.terminal or self.turn is not turn:
            return
        start = monotonic()
        task, self.answer = self.answer, None
        if self.source:
            self.source.clear_queue()
        await self.fence.cancel(turn.epoch, task)
        while not self.output.empty():
            self.output.get_nowait()
        if notify and turn.submitted:
            self.cancellations[turn.epoch] = start
            if len(self.cancellations) > 8:
                self.cancellations.pop(next(iter(self.cancellations)))
            await self.pipe.send("interrupt", epoch=turn.epoch)
        await self.terminal(turn, reason)

    async def capture_when_ready(self, track):
        async with asyncio.timeout(3):
            await self.ready.wait()
        await self.read_audio(track)

    async def read_audio(self, track):
        from pipecat.audio.vad.silero import SileroVADAnalyzer
        from pipecat.audio.vad.vad_analyzer import VADParams, VADState
        from pipecat.frames.frames import InputAudioRawFrame

        from pipecat.pipeline.pipeline import Pipeline
        from pipecat.pipeline.worker import PipelineParams, PipelineWorker
        from pipecat.processors.frame_processor import FrameProcessor
        from pipecat.workers.runner import WorkerRunner

        vad = SileroVADAnalyzer(
            sample_rate=16000,
            params=VADParams(start_secs=0.1, stop_secs=0.5, confidence=0.72, min_volume=0.1),
        )
        vad.set_sample_rate(16000)

        @dataclass(kw_only=True)
        class CaptureFrame(InputAudioRawFrame):
            completed: asyncio.Future

        class Ingress(FrameProcessor):
            async def process_frame(processor, frame, direction):
                await super().process_frame(frame, direction)
                if isinstance(frame, CaptureFrame):
                    try:
                        state = await vad.analyze_audio(frame.audio)
                        if state == VADState.QUIET:
                            self.reply_energy.observe_noise(frame.audio)
                        await self.process_pcm(
                            frame.audio, speech=state in (VADState.SPEAKING, VADState.STOPPING)
                        )
                    except (OSError, ValueError, TimeoutError) as error:
                        if not frame.completed.done():
                            frame.completed.set_exception(error)
                    else:
                        if not frame.completed.done():
                            frame.completed.set_result(None)
                else:
                    await processor.push_frame(frame, direction)

        frames = self.rtc.AudioStream.from_track(track=track, sample_rate=16000,
                                                 num_channels=1, frame_size_ms=20, capacity=16)
        pipeline = PipelineWorker(Pipeline([Ingress()]), enable_rtvi=False,
                                  params=PipelineParams(audio_in_sample_rate=16000))
        runner = WorkerRunner(handle_sigint=False, handle_sigterm=False)
        await runner.add_workers(pipeline)
        runner_task = asyncio.create_task(runner.run())
        try:
            async with AsyncExitStack() as stack:
                stack.push_async_callback(vad.cleanup)
                stack.push_async_callback(frames.aclose)
                async for event in frames:
                    done = asyncio.get_running_loop().create_future()
                    await pipeline.queue_frame(CaptureFrame(bytes(event.frame.data.cast("B")), 16000, 1,
                                                            completed=done))
                    async with asyncio.timeout(3):
                        await done
        finally:
            await runner.cancel()
            await asyncio.gather(runner_task, return_exceptions=True)

    async def process_pcm(self, audio, *, speech):
        if self.detector.capture is None:
            speech = speech and self.reply_energy.permits(audio)
            self.speech_frames = self.speech_frames + 1 if speech else 0
            speech = self.speech_frames >= 3
        onset, pcm = self.detector.feed(audio, speech=speech)
        if onset:
            self.speech_frames = 0
            previous = self.turn
            async with self.cutoff:
                if self.turn is not previous:
                    return
                if previous and not previous.terminal:
                    # During audible output, retain candidate PCM for the phone's
                    # local confirmation. Allow independent VAD in quiet gaps.
                    if (previous.started and not previous.first) or self.reply_energy.active:
                        return
                    await self._interrupt(previous, True, "interrupted")
                await self.begin_turn()
        if pcm is not None and self.turn and not self.turn.terminal and not self.turn.started:
            turn = self.turn
            turn.started = monotonic()
            self.answer = asyncio.create_task(self.reply(turn, pcm))

    async def begin_turn(self):
        self.turn = Turn(str(uuid4()), self.fence.advance())
        await self.send("listening", self.turn)

    async def reply(self, turn, pcm):
        try:
            with instrument.stage("voice.stt"):
                result = (await infer(self.settings, "stt", wav_for(pcm))).decode().strip()
            if not result:
                await self.terminal(turn, "complete", outcome="no_speech")
                return
            if len(result) > 512:
                await self.terminal(turn, "error")
                return
            await self.send("transcript", turn, text=result)
            turn.submitted = True
            await self.pipe.send("final", epoch=turn.epoch, turn=turn.id, text=result)
            async with asyncio.timeout(60):
                await self.play(turn)
            await self.terminal(turn, "complete")
        except (TimeoutError, OSError, UnicodeError, ValueError):
            await self.pipe.send("interrupt", epoch=turn.epoch)
            await self.terminal(turn, "error")

    async def play(self, turn):
        next_item = await self.output.get()
        if next_item is None:
            return
        first_wav = await self.synthesize(next_item)
        source = self.rtc.AudioSource(24000, 1, queue_size_ms=80)
        self.source = source
        published = None
        try:
            track = self.rtc.LocalAudioTrack.create_audio_track(f"reply-{turn.epoch}", source)
            opts = self.rtc.TrackPublishOptions(source=self.rtc.TrackSource.SOURCE_MICROPHONE)
            published = await self.room.local_participant.publish_track(track, opts)
            turn.sid = published.sid
            turn.played = asyncio.Event()
            await self.send("answer", turn, track_sid=turn.sid)
            # Allow the subscribed receiver to open its audio device.
            for _ in range(16):
                await source.capture_frame(self.rtc.AudioFrame(bytes(960), 24000, 1, 480))
            wav_data = first_wav
            while True:
                with wave.open(BytesIO(wav_data), "rb") as wav:
                    if (wav.getframerate(), wav.getnchannels(), wav.getsampwidth()) != (24000, 1, 2):
                        raise ValueError("Unexpected TTS audio format")
                    while pcm := wav.readframes(480):
                        if len(pcm) < 960:
                            pcm = pcm.ljust(960, b"\0")
                        self.reply_energy.observe(pcm)
                        playback = live_reply_pcm(pcm)
                        if not turn.first and any(playback):
                            turn.first = True
                            instrument.voice("first_audio", monotonic() - turn.started)
                        await source.capture_frame(self.rtc.AudioFrame(playback, 24000, 1, 480))
                next_item = await self.output.get()
                if next_item is None:
                    break
                wav_data = await self.synthesize(next_item)
            # Give the receiver jitter buffer time to play the final speech samples.
            if turn.first:
                for _ in range(6):
                    await source.capture_frame(self.rtc.AudioFrame(bytes(960), 24000, 1, 480))
            await source.wait_for_playout()
            await self.room.local_participant.unpublish_track(published.sid)
            published = None
            async with asyncio.timeout(2):
                await turn.played.wait()
        finally:
            self.source = None
            source.clear_queue()
            if published is not None:
                async with asyncio.timeout(1):
                    await self.room.local_participant.unpublish_track(published.sid)
            await source.aclose()

    async def synthesize(self, item):
        text, parent = item
        attached = context.attach(parent) if parent is not None else None
        try:
            with instrument.stage("voice.tts"):
                return await infer(self.settings, "tts", text.encode())
        finally:
            if attached is not None:
                context.detach(attached)

    async def hub_events(self):
        part = 0
        current = 0
        while True:
            kind, payload = await self.pipe.read()
            if kind == "cancel" and set(payload) == {"epoch"}:
                start = self.cancellations.pop(payload["epoch"], None)
                if start is not None:
                    instrument.voice("cancel.duration", monotonic() - start)
                    continue
            turn = self.turn
            if (turn is None or turn.terminal or not self.fence.accepts(turn.epoch)
                    or payload.get("epoch") != turn.epoch):
                continue
            if turn.epoch != current:
                current, part = turn.epoch, 0
            if kind == "cancel":
                await self.interrupt(turn, reason=payload.get("reason", "interrupted"))
            elif kind == "draft_ready":
                await self.send("job_draft_ready", turn)
            elif kind == "offer":
                await self.send("release_offer", turn, **{k: v for k, v in payload.items() if k != "epoch"})
            elif kind == "finish":
                self.output.put_nowait(None)
            elif kind == "text" and payload.get("part") == part:
                text = payload.get("text")
                if not isinstance(text, str) or not 1 <= len(text) <= 512:
                    raise ValueError("Invalid speech text fragment")
                self.output.put_nowait((text, self.pipe.parent))
                part += 1
            else:
                raise ValueError("Invalid Hub frame")

    async def run(self, deadline):
        tasks = {asyncio.create_task(func()) for func in
                 (self.room_events, self.hub_events, self.closed.wait)}
        try:
            async with asyncio.timeout(max(0, deadline - time())):
                done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
                for task in done:
                    task.result()
        finally:
            tasks.update(task for task in (self.capture, self.answer) if task is not None)
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)


async def serve():
    from livekit import rtc

    configure("ave-voice", os.getenv("AVE_OTLP_ENDPOINT", ""))
    root = Path(os.environ.get("AVE_SPEECH_DIR", "/models/speech"))
    settings = SimpleNamespace(speech={operation: WarmSpeech(root, operation) for operation in ("stt", "tts")})
    slot = asyncio.Lock()

    async def handle(reader, writer):
        pipe = Pipe(reader, writer)
        if slot.locked():
            await pipe.close()
            return
        async with slot:
            room = rtc.Room()
            try:
                async with asyncio.timeout(10):
                    kind, payload = await pipe.read()
                    if kind != "open" or set(payload) != {"session_id", "token", "deadline"}:
                        raise ValueError("Invalid worker registration")
                    sid = str(uuid4_value(payload["session_id"]))
                    deadline = payload["deadline"]
                    if type(deadline) not in (int, float) or not 0 < deadline - time() <= 600:
                        raise ValueError("Invalid worker deadline")
                    call = Call(rtc, room, pipe, sid, settings)
                    call.register()
                    await room.connect(INTERNAL_WSS, payload["token"], rtc.RoomOptions(auto_subscribe=True))
                    if room.name != f"ave-v-{sid}" or room.local_participant.identity != f"w-{sid}":
                        raise ValueError("Worker identity mismatch")
                    await pipe.send("ready")
                await call.run(deadline)
            except (OSError, ValueError, TimeoutError, asyncio.IncompleteReadError, asyncio.QueueFull):
                pass
            finally:
                await room.disconnect()
                await pipe.close()

    os.umask(0o077)
    if SOCKET.exists() and SOCKET.is_socket():
        SOCKET.unlink()
    async with AsyncExitStack() as stack:
        for model in settings.speech.values():
            await stack.enter_async_context(model)
        server = await asyncio.start_unix_server(handle, path=SOCKET, limit=16384)
        async with server:
            await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(serve())
