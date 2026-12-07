"""Report space on the system volume for AVE's read-only desktop action."""

import json
import os
from pathlib import Path
import shutil
import sys


def disk_space() -> dict[str, str | int]:
    # On Windows the system directory may be on a drive other than C:.
    volume = Path(os.environ["SystemRoot"]).anchor if os.name == "nt" else "/"
    usage = shutil.disk_usage(volume)
    return {
        "action": "disk_space",
        "volume": volume,
        "total_bytes": usage.total,
        "used_bytes": usage.used,
        "free_bytes": usage.free,
    }


def main() -> int:
    try:
        report = disk_space()
    except OSError as error:
        print(f"Could not read disk usage: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report))
    return 0


if __name__ == "__main__":
    sys.exit(main())
