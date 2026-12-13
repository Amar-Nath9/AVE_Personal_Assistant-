"""LiveKit room ownership and the Hub side of the speech channel."""
import asyncio
from contextlib import aclosing
from dataclasses import dataclass, field
from datetime import timedelta
from hashlib import sha256
from time import monotonic
from uuid import UUID
import json
from pathlib import Path

import aiohttp
from livekit import api

from ave_shared.client import ChatRequest, uuid4_value
from .auth import Rejected
from . import router as routing
from .chat_service import check_evidence, stream
from .duplex_pipeline import checked_transcript
from .duplex_drafts import make_draft
from .duplex_pipe import Pipe, SOCKET
from .telemetry import instrument
from .voice_service import VOICE_SCOPES


@dataclass(slots=True)
class CloudOffer:
    turn: UUID
    digest: str
    consent: dict
    deadline: float
    released: asyncio.Event = field(default_factory=asyncio.Event)


class LiveMedia:
    def __init__(self, state, key_path):
        with Path(key_path).open("rb") as file:
            keys = json.loads(file.read(4097))
        if state.settings.livekit_internal_url != "http://voice-sfu:7880":
            raise ValueError("Invalid internal voice origin")
        if not isinstance(keys, dict) or len(keys) != 1:
            raise ValueError("One LiveKit key required")
        self.key, self.secret = next(iter(keys.items()))
        if len(self.key) < 8 or not isinstance(self.secret, str) or len(self.secret) < 32:
            raise ValueError("Invalid LiveKit key")
        self.state = state
        self.tasks = {}
        self.offers = {}
        self.drafts = {}

    def client(self):
        return api.LiveKitAPI(self.state.settings.livekit_internal_url, self.key, self.secret,
                              timeout=aiohttp.ClientTimeout(total=3), failover=False)

    @staticmethod
    def room(sid):
        return f"ave-v-{sid}"

    def token(self, sid, prefix, seconds):
        grant = api.VideoGrants(room_join=True, room=self.room(sid), can_subscribe=True,
                                can_publish=True, can_publish_data=True,
                                can_publish_sources=["microphone"], can_update_own_metadata=False)
        return (api.AccessToken(self.key, self.secret).with_identity(f"{prefix}-{sid}")
                .with_grants(grant).with_ttl(timedelta(seconds=seconds)).to_jwt())

    async def recover(self):
        async with self.client() as client:
            try:
                rooms = await client.room.list_rooms(api.ListRoomsRequest())
            except (api.TwirpError, aiohttp.ClientError) as error:
                raise OSError("Room recovery unavailable") from error
            for room in rooms.rooms:
                if room.name.startswith("ave-v-"):
                    try:
                        sid = uuid4_value(room.name[6:])
                    except ValueError:
                        continue
                    await self.close(sid)

    async def open(self, sid, deadline):
        seconds = min(30, int(deadline - self.state.clock()))
        if seconds < 1:
            raise OSError("Expired media admission")
        pipe = None
        try:
            async with self.client() as client:
                await client.room.create_room(api.CreateRoomRequest(name=self.room(sid),
                                                                    max_participants=2, empty_timeout=30,
                                                                    departure_timeout=5))
            pipe = Pipe(*await asyncio.open_unix_connection(SOCKET))
            await pipe.send("open", session_id=str(sid), token=self.token(sid, "w", seconds),
                            deadline=deadline)
            if await pipe.read() != ("ready", {}):
                raise OSError("Worker unavailable")
            self.tasks[sid] = asyncio.create_task(self._serve(sid, pipe))
            return self.token(sid, "c", seconds)
        except (OSError, ValueError, asyncio.IncompleteReadError, api.TwirpError, aiohttp.ClientError, TimeoutError) as error:
            if pipe is not None:
                await pipe.close()
            raise OSError("Media unavailable") from error
        except asyncio.CancelledError:
            if pipe is not None:
                await pipe.close()
            raise

    async def _serve(self, sid, pipe):
        task = None
        epoch = 0
        try:
            while True:
                kind, payload = await pipe.read()
                if kind == "interrupt" and set(payload) == {"epoch"} and type(payload["epoch"]) is int:
                    if payload["epoch"] != epoch:
                        continue
                    self.drafts.pop(sid, None)
                    if task is not None:
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                        task = None
                    await pipe.send("cancel", epoch=epoch)
                elif kind == "final" and set(payload) == {"epoch", "turn", "text"}:
                    active = self.state.duplex_sessions.active
                    if active is None or active.grant.session_id != sid or payload["epoch"] <= epoch:
                        raise ValueError("Stale turn")
                    if task is not None:
                        task.cancel()
                        await asyncio.gather(task, return_exceptions=True)
                    self.drafts.pop(sid, None)
                    epoch = payload["epoch"]
                    task = asyncio.create_task(self._answer(sid, active.identity, pipe, epoch, payload))
                elif kind == "timing" and set(payload) == {"kind", "ms"}:
                    milliseconds = payload["ms"]
                    if type(milliseconds) is int and 0 <= milliseconds <= 60000:
                        instrument.voice(payload["kind"], milliseconds / 1000)
                else:
                    raise ValueError("Unexpected worker frame")
        except (OSError, ValueError, asyncio.IncompleteReadError, TimeoutError):
            pass
        finally:
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            self.drafts.pop(sid, None)
            await pipe.close()

    async def release(self, sid, identity, request):
        offer = self.offers.get(sid)
        view = await routing.checked_policy(self.state, identity, VOICE_SCOPES)
        if view.privacy_mode != "ALLOW_CLOUD":
            raise Rejected(403, "forbidden")
        consent = request.model_dump(include={"provider", "origin"})
        if (offer is None or self.offers.get(sid) is not offer or monotonic() >= offer.deadline
                or offer.released.is_set() or offer.turn != request.turn or offer.digest != request.digest
                or offer.consent != consent or routing.provider(self.state.settings) != consent):
            raise Rejected(409, "release_conflict")
        offer.released.set()

    async def consent(self, sid, identity, pipe, epoch, request):
        tier, classified = routing.classify(request.query)
        if tier != 2:
            return None
        _, passages = classified
        advertised = routing.provider(self.state.settings)
        view = await routing.checked_policy(self.state, identity, VOICE_SCOPES)
        if advertised["provider"] == "off" or view.privacy_mode != "ALLOW_CLOUD":
            return None
        digest = sha256(json.dumps(passages, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()
        offer = CloudOffer(request.request_id, digest, advertised, monotonic() + 30)
        self.offers[sid] = offer
        try:
            await pipe.send("offer", epoch=epoch, passages=passages, digest=digest, **advertised)
            async with asyncio.timeout(30):
                await offer.released.wait()
            from types import SimpleNamespace
            return SimpleNamespace(model_dump=lambda: dict(advertised))
        except TimeoutError:
            return None
        finally:
            if self.offers.get(sid) is offer:
                self.offers.pop(sid)

    async def _answer(self, sid, identity, pipe, epoch, payload):
        part = 0
        try:
            utterance = checked_transcript(payload["text"])
            request = ChatRequest(request_id=uuid4_value(payload["turn"]), query=utterance)
            draft = await make_draft(self.state, identity, request)
            if draft:
                self.drafts[sid] = draft
                await pipe.send("draft_ready", epoch=epoch)
                await pipe.send("text", epoch=epoch, part=0, text="Review the proposed job on your phone.")
                await pipe.send("finish", epoch=epoch)
                return
            consent = await self.consent(sid, identity, pipe, epoch, request)
            with instrument.stage("voice.turn"):
                async with aclosing(stream(self.state, identity, VOICE_SCOPES, request, consent)) as chunks:
                    pending = ""
                    async for chunk, citations in chunks:
                        pending += chunk.text
                        while len(pending) >= 280 or any(c in pending for c in ".!?\n"):
                            stop = next((i + 1 for i, c in enumerate(pending[:280]) if c in ".!?\n"),
                                        min(280, len(pending)))
                            segment, pending = pending[:stop], pending[stop:]
                            if segment.strip():
                                await check_evidence(self.state.store, identity, VOICE_SCOPES, citations)
                                await pipe.send("text", epoch=epoch, part=part, text=segment)
                                part += 1
                    if pending.strip():
                        await check_evidence(self.state.store, identity, VOICE_SCOPES, citations)
                        await pipe.send("text", epoch=epoch, part=part, text=pending)
                await pipe.send("finish", epoch=epoch)
        except Rejected as error:
            await pipe.send("cancel", epoch=epoch,
                            reason="denied" if error.status in (401, 403) else "interrupted")
        except (OSError, TimeoutError, ValueError, TypeError):
            await pipe.send("cancel", epoch=epoch, reason="error")

    async def joined(self, sid):
        task = self.tasks.get(sid)
        if task is None or task.done():
            raise OSError("Speech worker disconnected")
        try:
            async with self.client() as client:
                found = await client.room.list_participants(api.ListParticipantsRequest(room=self.room(sid)))
            return any(item.identity == f"c-{sid}" for item in found.participants)
        except (api.TwirpError, aiohttp.ClientError, TimeoutError) as error:
            raise OSError("Room unavailable") from error

    async def close(self, sid):
        task = self.tasks.pop(sid, None)
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        try:
            async with self.client() as client:
                await client.room.delete_room(api.DeleteRoomRequest(room=self.room(sid)))
        except aiohttp.ClientError as error:
            raise OSError("Room deletion unavailable") from error
        except api.TwirpError as error:
            if error.code != "not_found":
                raise OSError("Room deletion failed") from error
