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

The action runs locally with the current user's permissions and has no package
dependencies. The next integration milestone is to invoke this fixed action
on the paired desktop from an Android OpenClaw conversation.
