"""Signal socket handlers to close after committed presence changes."""

import asyncio
import logging

import asyncpg


class Sweeper:
    def __init__(self, store):
        self.store = store
        self.sockets = {}

    def supersede(self, connection):
        signal = self.sockets.get(connection)
        if signal is not None:
            signal.set()

    async def tick(self):
        for connection in await self.store.sweep():
            self.supersede(connection)

    async def run(self):
        while True:
            await asyncio.sleep(5)
            try:
                await self.tick()
            except (asyncpg.PostgresError, OSError, TimeoutError):
                logging.getLogger(__name__).warning("Presence sweep could not reach PostgreSQL")
