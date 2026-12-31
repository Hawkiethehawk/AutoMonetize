"""AES-256-GCM encrypted Tools Engine session file helpers (zero plaintext on disk)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from aumo.core.crypto import SecretEnvelope, SecretsProvider

TOOLS_SESSION_AAD = "tools-engine/v1/session"


def save_tools_session(
    session_path: Path,
    payload: dict[str, Any],
    secrets: SecretsProvider,
    *,
    aad: str = TOOLS_SESSION_AAD,
) -> Path:
    """Encrypt and atomically persist a Tools Engine session payload as JSON envelope."""
    envelope = secrets.encrypt_json(payload, aad=aad)
    session_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = session_path.with_suffix(session_path.suffix + ".tmp")
    tmp_path.write_text(envelope.to_json(), encoding="utf-8")
    tmp_path.replace(session_path)
    return session_path


def load_tools_session(
    session_path: Path,
    secrets: SecretsProvider,
    *,
    aad: str = TOOLS_SESSION_AAD,
) -> dict[str, Any]:
    """Decrypt and return the full Tools Engine session payload from an envelope file."""
    envelope = SecretEnvelope.from_json(session_path.read_text(encoding="utf-8"))
    return secrets.decrypt_json(envelope, expected_aad=aad)


def load_tools_session_token(
    session_path: Path,
    secrets: SecretsProvider,
    *,
    aad: str = TOOLS_SESSION_AAD,
) -> str:
    """Return the decrypted Tools Engine `token` string, or empty string if missing."""
    data = load_tools_session(session_path, secrets, aad=aad)
    token = data.get("token")
    return token.strip() if isinstance(token, str) else ""


def load_tools_session_storage_state(
    session_path: Path,
    secrets: SecretsProvider,
    *,
    aad: str = TOOLS_SESSION_AAD,
) -> dict[str, Any] | None:
    """Return the decrypted in-memory Playwright `storage_state` dict, if present."""
    data = load_tools_session(session_path, secrets, aad=aad)
    state = data.get("storage_state")
    return state if isinstance(state, dict) else None
