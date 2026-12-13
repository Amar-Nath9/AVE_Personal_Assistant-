"""Consume one source-side, user-triggered Windows window capture."""
import asyncio
from datetime import datetime, timedelta, timezone
from io import BytesIO
import sys
from uuid import uuid4

from .desktop_ui import foreground


class LocalCapture:
    def __init__(self):
        self.preview = None

    async def consent(self, surface):
        if sys.platform != "win32" or not sys.stdin.isatty():
            raise ValueError("Local interactive capture required")
        answer = await asyncio.to_thread(input, f"Inspect one window for {surface.alias}? Type inspect: ")
        if answer != "inspect":
            return
        print("Bring the allowed application to the foreground within five seconds.", flush=True)
        await asyncio.sleep(5)
        data = await asyncio.to_thread(capture_window, surface)
        turn = uuid4()
        self.preview = (turn, surface.alias, datetime.now(timezone.utc) + timedelta(seconds=60), data)
        print(f"Local screen turn {turn} expires in 60 seconds.", flush=True)

    def take(self, call):
        record = self.preview
        if not record or record[:2] != (call.args.turn, call.args.surface) or call.args.provider != "local":
            raise ValueError("No matching local capture")
        self.preview = None
        if record[2] <= datetime.now(timezone.utc):
            raise ValueError("Capture expired")
        return record[3]


def capture_window(surface):
    from PIL import ImageGrab
    import win32gui
    from pywinauto import Desktop

    hwnd, pid, _ = foreground(surface)
    import ctypes
    from ctypes import wintypes

    affinity = wintypes.DWORD()
    if (not win32gui.IsWindowVisible(hwnd)
            or not ctypes.windll.user32.GetWindowDisplayAffinity(wintypes.HWND(hwnd), ctypes.byref(affinity))
            or affinity.value != 0):
        raise ValueError("Protected or invisible window")
    window = Desktop(backend="uia").window(handle=hwnd).wrapper_object()
    if any(control.element_info.element.CurrentIsPassword for control in window.descendants(depth=8)):
        raise ValueError("Window contains protected fields")
    if win32gui.GetForegroundWindow() != hwnd:
        raise ValueError("Foreground changed")
    image = ImageGrab.grab(window=hwnd).convert("RGB")
    try:
        if win32gui.GetForegroundWindow() != hwnd or foreground(surface)[1] != pid:
            raise ValueError("Foreground changed during capture")
        image.thumbnail((1280, 720))
        buffer = BytesIO()
        image.save(buffer, format="PNG")
        result = buffer.getvalue()
        if len(result) > 1024 * 1024:
            raise ValueError("Window image too large")
        return result
    finally:
        image.close()
