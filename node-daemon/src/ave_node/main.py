"""Start one enrolled node with explicitly configured capabilities."""

import argparse
import asyncio
import logging
import os
from pathlib import Path
from threading import Event

from .indexer import Indexer
from .sync import send
import platform
from uuid import UUID

from ave_shared.models import DeviceOS, DeviceStatus, NodeCapabilities, NodeHeartbeat
from .client import NodeClient


async def run_operator(client, path, indexer=None):
    from .operator import run
    async with asyncio.TaskGroup() as tasks:
        tasks.create_task(run(client, path))
        tasks.create_task(run_indexed(client, indexer) if indexer else client.run())


async def run_indexed(client, indexer):
    stop = Event()
    scan = asyncio.create_task(asyncio.to_thread(indexer.run, stop))
    try:
        async with asyncio.TaskGroup() as group:
            group.create_task(client.run())
            group.create_task(send(client, indexer))
            await asyncio.shield(scan)
    finally:
        stop.set()
        await scan


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gateway", required=True)
    parser.add_argument("--device-id", type=UUID, required=True)
    credentials = parser.add_mutually_exclusive_group(required=True)
    credentials.add_argument("--token-file", type=Path)
    credentials.add_argument("--identity-file", type=Path)
    parser.add_argument("--memory-bytes", type=int, required=True)
    devices = {"Windows": DeviceOS.WINDOWS, "Linux": DeviceOS.LINUX, "Darwin": DeviceOS.MACOS}
    parser.add_argument("--os", choices=list(DeviceOS), default=devices.get(platform.system()))
    parser.add_argument("--status", choices=["online", "sleeping"], default="online")
    parser.add_argument("--once", action="store_true", help="Send one HTTP heartbeat")
    parser.add_argument('--index-config', type=Path)
    parser.add_argument('--operator-config', type=Path)
    args = parser.parse_args()
    if args.os is None:
        parser.error("Specify the enrolled operating system")
    heartbeat = NodeHeartbeat(device_id=args.device_id, os=DeviceOS(args.os), status=DeviceStatus(args.status),
                              capabilities=NodeCapabilities(cpu_cores=os.cpu_count() or 1,
                                                            memory_bytes=args.memory_bytes, tools=[]))
    broker = None
    if args.identity_file:
        from .identity import Broker, read_identity
        from ave_shared.pairing import private_origin

        broker = Broker(read_identity(args.identity_file))
        if broker.device != args.device_id or broker.origin != private_origin(args.gateway):
            parser.error("Identity does not match the configured node or Hub")
    client = NodeClient(args.gateway, args.token_file, heartbeat, broker=broker)
    protected_path = args.identity_file or args.token_file
    logging.basicConfig(level=logging.INFO)
    if args.once:
        asyncio.run(client.post_heartbeat())
    elif args.operator_config:
        indexer = Indexer(args.index_config, args.device_id, protected_path) if args.index_config else None
        asyncio.run(run_operator(client, args.operator_config, indexer))
    elif args.index_config:
        indexer = Indexer(args.index_config, args.device_id, protected_path)
        asyncio.run(run_indexed(client, indexer))
    else:
        asyncio.run(client.run())


if __name__ == "__main__":
    main()
