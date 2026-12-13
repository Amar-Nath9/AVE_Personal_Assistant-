"""Single-process admission and fenced room cleanup."""
import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from uuid import UUID, uuid4

from ave_shared.duplex import VoiceGrant
from .auth import Rejected


@dataclass(slots=True)
class Active:
    identity: object
    request: UUID
    grant: VoiceGrant

    def owned_by(self, identity):
        claims = self.identity.claims
        return (claims.sub, claims.login) == (identity.claims.sub, identity.claims.login)


class Sessions:
    def __init__(self, state, media):
        self.state = state
        self.media = media
        self.lock = asyncio.Lock()
        self.active = None
        self.closed = {}
        self.pending_cleanup = None

    def now(self):
        return datetime.fromtimestamp(self.state.clock(), timezone.utc)

    async def open(self, identity, request):
        async with self.lock:
            now = self.now()
            if self.active:
                current = self.active
                if not current.owned_by(identity):
                    raise Rejected(429, "busy")
                if (current.request == request and now < current.grant.join_expires_at
                        and current.grant.session_expires_at.timestamp() <= identity.claims.exp):
                    return current.grant
                raise Rejected(409, "active_session")
            if self.pending_cleanup is not None:
                raise Rejected(503, "unavailable")
            sid = uuid4()
            deadline = min(identity.claims.exp, now.timestamp() + 600)
            if deadline <= now.timestamp():
                raise Rejected(401, "unauthenticated")
            try:
                async with asyncio.timeout(10):
                    token = await self.media.open(sid, deadline)
                grant = VoiceGrant(v=1, session_id=sid, room=f"ave-v-{sid}",
                                   wss_url=self.state.settings.livekit_wss_url, token=token,
                                   join_expires_at=datetime.fromtimestamp(min(now.timestamp()+30, deadline),
                                                                         timezone.utc),
                                   session_expires_at=datetime.fromtimestamp(deadline, timezone.utc))
                if self.now() >= grant.join_expires_at:
                    raise TimeoutError
            except (OSError, TimeoutError, ValueError, asyncio.CancelledError) as error:
                await self._remove(sid)
                if isinstance(error, asyncio.CancelledError):
                    raise
                raise Rejected(503, "unavailable") from None
            self.active = Active(identity, request, grant)
            return grant

    async def _remove(self, sid):
        self.pending_cleanup = sid
        try:
            async with asyncio.timeout(5):
                await self.media.close(sid)
        except (TimeoutError, OSError):
            return
        self.pending_cleanup = None

    async def _finish(self):
        current, self.active = self.active, None
        sid = current.grant.session_id
        self.closed[sid] = (current.identity.claims.sub, current.identity.claims.login,
                            self.state.clock() + 60)
        if len(self.closed) > 64:
            self.closed.pop(next(iter(self.closed)))
        await self._remove(sid)

    async def close(self, identity, sid):
        async with self.lock:
            if self.active and self.active.grant.session_id == sid and self.active.owned_by(identity):
                await self._finish()
                return
            receipt = self.closed.get(sid)
            if (receipt and receipt[:2] == (identity.claims.sub, identity.claims.login)
                    and receipt[2] > self.state.clock()):
                return
            raise Rejected(404, "not_found")

    async def sweep(self, authorize):
        async with self.lock:
            if self.pending_cleanup is not None:
                await self._remove(self.pending_cleanup)
            if not self.active:
                return
            current = self.active
            try:
                await authorize(current.identity)
                joined = await self.media.joined(current.grant.session_id)
                expired = self.now() >= current.grant.session_expires_at
                missed = not joined and self.now() >= current.grant.join_expires_at
                if expired or missed:
                    await self._finish()
            except (Rejected, OSError, TimeoutError):
                await self._finish()

    async def shutdown(self):
        async with self.lock:
            if self.active:
                await self._finish()
            elif self.pending_cleanup:
                await self._remove(self.pending_cleanup)
