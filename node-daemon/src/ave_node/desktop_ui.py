"""Single-control fallback in an explicitly provisioned Windows application."""
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
from typing import Literal

from ave_shared.client import Hash
from ave_shared.models import Contract
from ave_shared.operator_v1 import Alias

PROTECTED = re.compile(r"bank|payment|credential|password|checkout|login|upi|broker|finance|send|submit", re.I)


class DesktopControl(Contract):
    automation_id: Alias
    control_type: Literal["Button", "Edit"]


class Surface(Contract):
    alias: Alias
    executable_sha256: Hash
    controls: dict[Alias, DesktopControl]

    def fingerprint(self, hwnd, process, control, bounds):
        binding = self.controls[control]
        value = [self.alias, self.executable_sha256, hwnd, process, control,
                 binding.automation_id, binding.control_type, list(bounds)]
        return hashlib.sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


def foreground(surface):
    import win32api
    import win32con
    import win32gui
    import win32process

    hwnd = win32gui.GetForegroundWindow()
    title = win32gui.GetWindowText(hwnd)
    if not hwnd or not title or PROTECTED.search(title) or win32gui.IsIconic(hwnd):
        raise ValueError("Ineligible foreground window")
    _, pid = win32process.GetWindowThreadProcessId(hwnd)
    handle = win32api.OpenProcess(win32con.PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    try:
        executable = Path(win32process.GetModuleFileNameEx(handle, 0))
    finally:
        handle.Close()
    if PROTECTED.search(executable.name):
        raise ValueError("Protected foreground application")
    with executable.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != surface.executable_sha256:
            raise ValueError("Foreground application changed")
    return hwnd, pid, executable


def inspect_control(surface, alias):
    from pywinauto import Desktop

    binding = surface.controls[alias]
    if PROTECTED.search(binding.automation_id):
        raise ValueError("Protected control")
    hwnd, pid, executable = foreground(surface)
    window = Desktop(backend="uia").window(handle=hwnd).wrapper_object()
    candidates = window.descendants(auto_id=binding.automation_id, control_type=binding.control_type, depth=8)
    if len(candidates) != 1:
        raise ValueError("Expected one verified control")
    control = candidates[0]
    if (not control.is_visible() or not control.is_enabled()
            or control.element_info.element.CurrentIsPassword
            or PROTECTED.search(control.window_text())):
        raise ValueError("Protected or unavailable control")
    rect = control.rectangle()
    bounds = (rect.left, rect.top, rect.right, rect.bottom)
    if rect.width() <= 0 or rect.height() <= 0:
        raise ValueError("Control has no visible bounds")
    return control, surface.fingerprint(hwnd, pid, alias, bounds), executable


def apply(surface, call, frozen, deadline):
    if call.args.surface != surface.alias:
        raise ValueError("Surface does not match")
    _, current, executable = inspect_control(surface, call.args.control)
    if current != frozen:
        raise ValueError("Foreground control changed")
    command = "(Get-AuthenticodeSignature -LiteralPath $env:AVE_UIA_IMAGE).Status -eq 'Valid'"
    powershell = Path(os.environ["SystemRoot"]) / "System32/WindowsPowerShell/v1.0/powershell.exe"
    result = subprocess.run([str(powershell), "-NoProfile", "-NonInteractive", "-Command", command],
                            env=os.environ | {"AVE_UIA_IMAGE": str(executable)}, capture_output=True,
                            text=True, timeout=4, creationflags=subprocess.CREATE_NO_WINDOW, check=True)
    if result.stdout.strip() != "True":
        raise ValueError("Application signature is invalid")
    control, current, _ = inspect_control(surface, call.args.control)
    if current != frozen or datetime.now(timezone.utc) >= deadline:
        raise ValueError("Foreground control changed or grant expired")
    if call.tool == "desktop.click" and surface.controls[call.args.control].control_type == "Button":
        control.iface_invoke.Invoke()
    elif call.tool == "desktop.type" and surface.controls[call.args.control].control_type == "Edit":
        if PROTECTED.search(call.args.value) or control.iface_value.CurrentIsReadOnly:
            raise ValueError("Protected value field")
        control.iface_value.SetValue(call.args.value)
    else:
        raise ValueError("Unsupported scoped UIA pattern")
    return {"tool": call.tool, "outcome": "applied"}
