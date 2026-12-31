"""Cross-platform AES-256-GCM envelope encryption for AuMo v2 secrets.

Replaces legacy Windows DPAPI, PowerShell CliXML, and plaintext OAuth files.
Supports:
- EnvMasterKeyProvider (container/server via AUMO_MASTER_KEY)
- KeyringMasterKeyProvider (single-machine default via OS Keyring)
- PassphraseBundleCrypto (Scrypt + AES-256-GCM for portable export/import)
- RedactedSecret wrapper preventing accidental plaintext leakage in logs/repr
"""

from __future__ import annotations

import base64
import json
import os
from dataclasses import dataclass
from typing import Any, Protocol

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt

from aumo.core.errors import CryptoError

ENVELOPE_VERSION = 1
KEY_SIZE_BYTES = 32
NONCE_SIZE_BYTES = 12
SALT_SIZE_BYTES = 16
DEFAULT_KEYRING_SERVICE = "aumo-v2"
DEFAULT_KEYRING_USER = "master-key-v1"
REDACTED_MARKER = "<REDACTED>"


class RedactedSecret:
    """Wrapper holding sensitive plaintext while always rendering `<REDACTED>`."""

    __slots__ = ("_value",)

    def __init__(self, value: str) -> None:
        self._value = value

    def reveal(self) -> str:
        """Explicitly retrieve the secret value for immediate cryptographic/auth use."""
        return self._value

    def __repr__(self) -> str:
        return REDACTED_MARKER

    def __str__(self) -> str:
        return REDACTED_MARKER

    def __eq__(self, other: object) -> bool:
        if isinstance(other, RedactedSecret):
            return self._value == other._value
        return NotImplemented


@dataclass(frozen=True, slots=True)
class SecretEnvelope:
    """Serialized AES-256-GCM envelope stored in `account_secrets.envelope_json`."""

    version: int
    key_version: int
    nonce_b64: str
    ciphertext_b64: str
    aad: str

    def to_json(self) -> str:
        return json.dumps(
            {
                "v": self.version,
                "kv": self.key_version,
                "n": self.nonce_b64,
                "c": self.ciphertext_b64,
                "aad": self.aad,
            },
            separators=(",", ":"),
        )

    @classmethod
    def from_json(cls, raw: str) -> SecretEnvelope:
        try:
            data = json.loads(raw)
            return cls(
                version=int(data["v"]),
                key_version=int(data["kv"]),
                nonce_b64=str(data["n"]),
                ciphertext_b64=str(data["c"]),
                aad=str(data["aad"]),
            )
        except Exception as exc:
            raise CryptoError("Invalid secret envelope JSON") from exc


def _decode_key(raw: str) -> bytes:
    cleaned = raw.strip()
    if not cleaned:
        raise CryptoError("Master key is empty")
    try:
        key = base64.b64decode(cleaned, validate=True)
        if len(key) == KEY_SIZE_BYTES:
            return key
    except Exception:
        pass
    try:
        key = bytes.fromhex(cleaned)
        if len(key) == KEY_SIZE_BYTES:
            return key
    except ValueError:
        pass
    raise CryptoError(f"Master key must decode to exactly {KEY_SIZE_BYTES} bytes (base64 or hex)")


def generate_master_key_b64() -> str:
    """Generate a fresh 256-bit base64-encoded master key."""
    return base64.b64encode(os.urandom(KEY_SIZE_BYTES)).decode("ascii")


class MasterKeyProvider(Protocol):
    """Protocol returning versioned 256-bit AES master keys."""

    @property
    def current_version(self) -> int: ...

    def get_key(self, version: int | None = None) -> bytes: ...


class StaticMasterKeyProvider:
    """In-memory versioned master key provider (useful for testing and key rotation)."""

    def __init__(self, keys: dict[int, bytes], current_version: int | None = None) -> None:
        if not keys:
            raise CryptoError("At least one master key is required")
        for ver, key in keys.items():
            if len(key) != KEY_SIZE_BYTES:
                raise CryptoError(f"Key version {ver} must be {KEY_SIZE_BYTES} bytes")
        self._keys = dict(keys)
        self._current_version = current_version if current_version is not None else max(keys)
        if self._current_version not in self._keys:
            raise CryptoError(f"Current key version {self._current_version} not found")

    @property
    def current_version(self) -> int:
        return self._current_version

    def get_key(self, version: int | None = None) -> bytes:
        ver = self._current_version if version is None else version
        key = self._keys.get(ver)
        if key is None:
            raise CryptoError(f"Master key version {ver} not available")
        return key


class EnvMasterKeyProvider:
    """Reads AES-256 master key from an environment variable (or explicit value)."""

    def __init__(
        self,
        raw_key: str | None = None,
        *,
        env_var: str = "AUMO_MASTER_KEY",
        key_version: int = 1,
    ) -> None:
        value = raw_key if raw_key is not None else os.environ.get(env_var, "")
        self._key = _decode_key(value)
        self._version = key_version

    @property
    def current_version(self) -> int:
        return self._version

    def get_key(self, version: int | None = None) -> bytes:
        ver = self._version if version is None else version
        if ver != self._version:
            raise CryptoError(f"Env master key version {ver} not available (loaded v{self._version})")
        return self._key


class KeyringMasterKeyProvider:
    """Stores/retrieves the AES-256 master key in the OS Keyring."""

    def __init__(
        self,
        *,
        service_name: str = DEFAULT_KEYRING_SERVICE,
        account_name: str = DEFAULT_KEYRING_USER,
        auto_create: bool = True,
        key_version: int = 1,
    ) -> None:
        self._service = service_name
        self._account = account_name
        self._auto_create = auto_create
        self._version = key_version
        self._cached_key: bytes | None = None

    @property
    def current_version(self) -> int:
        return self._version

    def get_key(self, version: int | None = None) -> bytes:
        ver = self._version if version is None else version
        if ver != self._version:
            raise CryptoError(f"Keyring master key version {ver} not available")
        if self._cached_key is not None:
            return self._cached_key
        try:
            import keyring
        except ImportError as exc:
            raise CryptoError("keyring package is required for KeyringMasterKeyProvider") from exc

        existing = keyring.get_password(self._service, self._account)
        if existing:
            self._cached_key = _decode_key(existing)
            return self._cached_key
        if not self._auto_create:
            raise CryptoError("No master key found in OS Keyring")
        new_b64 = generate_master_key_b64()
        keyring.set_password(self._service, self._account, new_b64)
        self._cached_key = _decode_key(new_b64)
        return self._cached_key


class SecretsProvider:
    """High-level AES-256-GCM envelope encryptor/decryptor bound to logical AAD."""

    def __init__(self, key_provider: MasterKeyProvider) -> None:
        self._key_provider = key_provider

    @property
    def current_key_version(self) -> int:
        return self._key_provider.current_version

    def encrypt_bytes(self, plaintext: bytes, *, aad: str) -> SecretEnvelope:
        key_ver = self._key_provider.current_version
        key = self._key_provider.get_key(key_ver)
        nonce = os.urandom(NONCE_SIZE_BYTES)
        aesgcm = AESGCM(key)
        ct = aesgcm.encrypt(nonce, plaintext, aad.encode("utf-8"))
        return SecretEnvelope(
            version=ENVELOPE_VERSION,
            key_version=key_ver,
            nonce_b64=base64.b64encode(nonce).decode("ascii"),
            ciphertext_b64=base64.b64encode(ct).decode("ascii"),
            aad=aad,
        )

    def decrypt_bytes(self, envelope: SecretEnvelope, *, expected_aad: str) -> bytes:
        if envelope.version != ENVELOPE_VERSION:
            raise CryptoError(f"Unsupported envelope version: {envelope.version}")
        if envelope.aad != expected_aad:
            raise CryptoError("Secret envelope AAD mismatch")
        key = self._key_provider.get_key(envelope.key_version)
        nonce = base64.b64decode(envelope.nonce_b64)
        ct = base64.b64decode(envelope.ciphertext_b64)
        aesgcm = AESGCM(key)
        try:
            return aesgcm.decrypt(nonce, ct, expected_aad.encode("utf-8"))
        except InvalidTag as exc:
            raise CryptoError("Secret authentication failed (wrong key or tampered data)") from exc

    def encrypt_json(self, payload: dict[str, Any], *, aad: str) -> SecretEnvelope:
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        return self.encrypt_bytes(raw, aad=aad)

    def decrypt_json(self, envelope: SecretEnvelope, *, expected_aad: str) -> dict[str, Any]:
        raw = self.decrypt_bytes(envelope, expected_aad=expected_aad)
        try:
            data = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            raise CryptoError("Decrypted secret is not valid JSON") from exc
        if not isinstance(data, dict):
            raise CryptoError("Decrypted secret payload must be a JSON object")
        return data

    def re_encrypt(self, envelope: SecretEnvelope, *, expected_aad: str) -> SecretEnvelope:
        """Re-encrypt an envelope under the provider's current master key version."""
        plaintext = self.decrypt_bytes(envelope, expected_aad=expected_aad)
        return self.encrypt_bytes(plaintext, aad=expected_aad)


class PassphraseBundleCrypto:
    """Scrypt + AES-256-GCM encryption for portable `aumo account export/import` bundles."""

    _SCRYPT_N = 2**14
    _SCRYPT_R = 8
    _SCRYPT_P = 1
    _BUNDLE_AAD = b"aumo-v2-account-bundle-v1"

    @classmethod
    def _derive_key(cls, passphrase: str, salt: bytes) -> bytes:
        if len(passphrase) < 8:
            raise CryptoError("Export passphrase must be at least 8 characters")
        kdf = Scrypt(
            salt=salt,
            length=KEY_SIZE_BYTES,
            n=cls._SCRYPT_N,
            r=cls._SCRYPT_R,
            p=cls._SCRYPT_P,
        )
        return kdf.derive(passphrase.encode("utf-8"))

    @classmethod
    def encrypt_bundle(cls, payload: dict[str, Any], passphrase: str) -> str:
        salt = os.urandom(SALT_SIZE_BYTES)
        nonce = os.urandom(NONCE_SIZE_BYTES)
        key = cls._derive_key(passphrase, salt)
        raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        ct = AESGCM(key).encrypt(nonce, raw, cls._BUNDLE_AAD)
        return json.dumps(
            {
                "format": "aumo-bundle-v1",
                "kdf": "scrypt",
                "salt": base64.b64encode(salt).decode("ascii"),
                "nonce": base64.b64encode(nonce).decode("ascii"),
                "ciphertext": base64.b64encode(ct).decode("ascii"),
            },
            indent=2,
        )

    @classmethod
    def decrypt_bundle(cls, bundle_json: str, passphrase: str) -> dict[str, Any]:
        try:
            doc = json.loads(bundle_json)
            if doc.get("format") != "aumo-bundle-v1":
                raise CryptoError("Unsupported bundle format")
            salt = base64.b64decode(doc["salt"])
            nonce = base64.b64decode(doc["nonce"])
            ct = base64.b64decode(doc["ciphertext"])
        except CryptoError:
            raise
        except Exception as exc:
            raise CryptoError("Malformed bundle JSON") from exc

        key = cls._derive_key(passphrase, salt)
        try:
            raw = AESGCM(key).decrypt(nonce, ct, cls._BUNDLE_AAD)
            data = json.loads(raw.decode("utf-8"))
        except InvalidTag as exc:
            raise CryptoError("Invalid passphrase or corrupted bundle") from exc
        if not isinstance(data, dict):
            raise CryptoError("Bundle payload must be a JSON object")
        return data


def build_secrets_provider(backend: str, master_key: str = "") -> SecretsProvider:
    """Factory selecting Keyring or Env master key provider from settings."""
    mode = backend.strip().lower()
    if mode == "env":
        return SecretsProvider(EnvMasterKeyProvider(raw_key=master_key or None))
    if mode == "keyring":
        return SecretsProvider(KeyringMasterKeyProvider())
    raise CryptoError(f"Unsupported key backend: {backend!r} (expected 'keyring' or 'env')")
