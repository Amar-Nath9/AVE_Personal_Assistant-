from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[2]


def test_private_voice_services_publish_no_docker_ports():
    compose = (ROOT / "compose.yaml").read_text()
    for service in ("voice-tailnet", "livekit", "pipecat-worker", "otel-collector"):
        block = re.search(rf"(?m)^  {service}:\n((?:^    .*\n|^\n)+)", compose)
        assert block, service
        assert "ports:" not in block[1]
    assert "network_mode: service:voice-tailnet" in compose
    assert '127.0.0.1:8000:8000' in compose


def test_executable_speech_scratch_is_private():
    compose = (ROOT / "compose.yaml").read_text()
    scratch = "/run/ave-speech-tmp"
    for service in ("hub-api", "pipecat-worker"):
        match = re.search(rf"(?m)^  {service}:\n((?:^    .*\n|^\n)+)", compose)
        assert match
        assert "read_only: true" in match[1]
        assert f"TMP: {scratch}" in match[1]
        mount = match[1].split(f"{scratch}:", 1)[1].split('"', 1)[0]
        assert set(mount.split(",")) == {
            "rw", "exec", "nosuid", "nodev", "mode=0700", "uid=10001",
            "gid=10001", "size=64m",
        }
