import pytest

from ave_node.desktop_ui import DesktopControl, Surface


def test_allowlisted_control_and_frozen_fingerprint():
    surface = Surface(alias="notes", executable_sha256="1"*64,
                      controls={"editor": DesktopControl(automation_id="editor", control_type="Edit")})
    frozen = surface.fingerprint(12345, 43, "editor", (12, 18, 200, 100))
    assert frozen != surface.fingerprint(12345, 44, "editor", (12, 18, 200, 100))
    assert frozen != surface.fingerprint(12345, 43, "editor", (12, 18, 201, 100))
    with pytest.raises(KeyError):
        surface.fingerprint(12345, 43, "unknown", (12, 18, 200, 100))
