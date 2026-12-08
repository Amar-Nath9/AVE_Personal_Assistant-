"""Start one enrolled node with explicitly configured capabilities."""

import argparse
import asyncio
import logging
import os
from pathlib import Path
import platform
from uuid import UUID

from ave_shared.models import DeviceOS, DeviceStatus, NodeCapabilities, NodeHeartbeat
from .client import NodeClient


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--gateway", required=True)
    parser.add_argument("--device-id", type=UUID, required=True)
    parser.add_argument("--token-file", type=Path, required=True)
    parser.add_argument("--memory-bytes", type=int, required=True)
    devices = {"Windows": DeviceOS.WINDOWS, "Linux": DeviceOS.LINUX, "Darwin": DeviceOS.MACOS}
    parser.add_argument("--os", choices=list(DeviceOS), default=devices.get(platform.system()))
    parser.add_argument("--status", choices=["online", "sleeping"], default="online")
    parser.add_argument("--once", action="store_true", help="Send one HTTP heartbeat")
    args = parser.parse_args()
    if args.os is None:
        parser.error("Specify the enrolled operating system")
    heartbeat = NodeHeartbeat(device_id=args.device_id, os=DeviceOS(args.os), status=DeviceStatus(args.status),
                              capabilities=NodeCapabilities(cpu_cores=os.cpu_count() or 1,
                                                            memory_bytes=args.memory_bytes, tools=[]))
    client = NodeClient(args.gateway, args.token_file, heartbeat)
    logging.basicConfig(level=logging.INFO)
    asyncio.run(client.post_heartbeat() if args.once else client.run())


if __name__ == "__main__":
    main()
