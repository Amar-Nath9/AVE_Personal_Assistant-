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

    @classmethod
    def from_environment(cls) -> "Settings":
        login = os.environ["AVE_OWNER_LOGIN"]
        if not login.isascii() or not 1 <= len(login) <= 254 or any(c.isspace() for c in login):
            raise ValueError("Invalid AVE_OWNER_LOGIN")
        dsn = Path(os.environ["AVE_DATABASE_DSN_FILE"]).read_text(encoding="utf-8").strip()
        key = load_pem_public_key(Path(os.environ["AVE_PUBLIC_KEY_FILE"]).read_bytes())
        if not isinstance(key, Ed25519PublicKey):
            raise ValueError("An Ed25519 public key is required")
        return cls(dsn, login, key)
