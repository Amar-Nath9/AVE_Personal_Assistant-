"""Hub configuration loaded from environment and file-mounted secrets."""

from dataclasses import dataclass
import os
from pathlib import Path

from cryptography.hazmat.primitives.serialization import load_pem_public_key
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey


@dataclass(frozen=True, slots=True)
class Settings:
    database_dsn: str
    owner_login: str
    public_key: Ed25519PublicKey

    chat_model: str = ""
    ollama_url: str = "http://ollama:11434"
    voice_enabled: bool = False
    preview_enabled: bool = False
    speech_dir: Path = Path("/models/speech")
    cloud_provider: str = "off"
    cloud_url: str = ""
    cloud_model: str = ""
    cloud_key_file: str = ""
    nlp_dir: str = "/models/privacy/en"
    app_registry_file: str = ""
    operator_dir: str = "/run/ave-operator"

    duplex_enabled: bool = False
    livekit_wss_url: str = ""
    livekit_internal_url: str = "http://voice-sfu:7880"
    livekit_key_path: str = "/run/ave-operator/livekit-keys.yaml"
    otlp_endpoint: str = ""
    online_key: Ed25519PublicKey | None = None
    issuer_socket: str = ""
    accept_legacy_tokens: bool = True

    @classmethod
    def from_environment(cls) -> "Settings":
        login = os.environ["AVE_OWNER_LOGIN"]
        if not login.isascii() or not 1 <= len(login) <= 254 or any(c.isspace() for c in login):
            raise ValueError("Invalid AVE_OWNER_LOGIN")
        dsn = Path(os.environ["AVE_DATABASE_DSN_FILE"]).read_text(encoding="utf-8").strip()
        key = load_pem_public_key(Path(os.environ["AVE_PUBLIC_KEY_FILE"]).read_bytes())
        if not isinstance(key, Ed25519PublicKey):
            raise ValueError("An Ed25519 public key is required")
        online_path = os.getenv("AVE_ONLINE_PUBLIC_KEY_FILE", "")
        online = load_pem_public_key(Path(online_path).read_bytes()) if online_path else None
        if online is not None and not isinstance(online, Ed25519PublicKey):
            raise ValueError("An Ed25519 issuer public key is required")
        return cls(dsn, login, key, online_key=online,
                   issuer_socket=os.getenv("AVE_ISSUER_SOCKET", ""),
                   accept_legacy_tokens=os.getenv("AVE_ACCEPT_LEGACY_TOKENS", "true") == "true", chat_model=os.getenv("AVE_CHAT_MODEL", ""),
                   ollama_url=os.getenv("AVE_OLLAMA_URL", "http://ollama:11434").rstrip("/"),
                   voice_enabled=os.getenv("AVE_VOICE_ENABLED") == "true",
                   preview_enabled=os.getenv("AVE_PREVIEW_ENABLED") == "true",
                   speech_dir=Path(os.getenv("AVE_SPEECH_DIR", "/models/speech")),
                   cloud_provider=os.getenv("AVE_CLOUD_PROVIDER", "off"),
                   cloud_url=os.getenv("AVE_CLOUD_URL", ""), cloud_model=os.getenv("AVE_CLOUD_MODEL", ""),
                   cloud_key_file=os.getenv("AVE_CLOUD_KEY_FILE", ""),
                   nlp_dir=os.getenv("AVE_NLP_DIR", "/models/privacy/en"),
                   app_registry_file=os.getenv("AVE_APP_REGISTRY_FILE", ""),
                   duplex_enabled=os.getenv("AVE_DUPLEX_ENABLED") == "true",
                   livekit_wss_url=os.getenv("AVE_LIVEKIT_WSS_URL", ""),
                   livekit_internal_url=os.getenv("AVE_LIVEKIT_INTERNAL_URL", "http://voice-sfu:7880"),
                   livekit_key_path=os.getenv("AVE_LIVEKIT_KEY_PATH", "/run/ave-operator/livekit-keys.yaml"),
                   otlp_endpoint=os.getenv("AVE_OTLP_ENDPOINT", ""))
