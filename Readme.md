# AVE Personal Assistant

AVE is a personal assistant for operating paired devices from one conversation.
The first desktop action reports free space on the system volume.

## Try the first action

From the repository root, run this command with Python 3.

~~~powershell
python actions/disk_space.py
~~~

The command prints one JSON object with the volume and total, used and free
space in bytes. Divide free_bytes by 1,073,741,824 to display GiB. A failed
disk query writes to standard error and returns exit code 1.

## Connect the Windows gateway to AVE

From the repository root, use Python 3.12 or newer, uv, and the OpenClaw CLI.
The gateway and desktop tool run on the same Windows machine for this milestone.

~~~powershell
uv sync --locked
.\.venv\Scripts\python.exe check_mcp.py
openclaw.cmd --profile ave mcp add ave-desktop --command (Resolve-Path .venv\Scripts\python.exe).Path --arg (Resolve-Path ave_mcp.py).Path --include desktop_disk_space --connect-timeout 30
openclaw.cmd --profile ave mcp probe ave-desktop
~~~

The first check discovers and invokes the tool over stdio. The OpenClaw probe
should report one tool. The gateway starts the Python process on demand.
The tool has no arguments and reads the system volume of its execution host.
Use this same AVE profile when configuring chat, the model and Android pairing.
