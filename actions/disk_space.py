"""Report space on the system volume for AVE's read-only desktop action."""

import json
import os
from pathlib import Path
import shutil
import sys


def main() -> int:
    # On Windows the system directory may be on a drive other than C:.
    volume = Path(os.environ["SystemRoot"]).anchor if os.name == "nt" else "/"
    try:
        usage = shutil.disk_usage(volume)
    except OSError as error:
        print(f"Could not read disk usage for {volume}: {error}", file=sys.stderr)
        return 1

    print(json.dumps({
        "action": "disk_space",
        "volume": volume,
        "total_bytes": usage.total,
        "used_bytes": usage.used,
        "free_bytes": usage.free,
    }))
    return 0


if __name__ == "__main__":
    sys.exit(main())
