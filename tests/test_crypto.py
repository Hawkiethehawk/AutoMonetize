"""Tests for cross-platform AES-256-GCM envelope encryption and redaction."""

from __future__ import annotations

import os

import pytest

from aumo.core.crypto import (
    PassphraseBundleCrypto,
    RedactedSecret,
    SecretEnvelope,
    SecretsProvider,
    StaticMasterKeyProvider,
)
from aumo.core.errors import CryptoError


def test_encrypt_decrypt_roundtrip_and_aad_binding() -> None:
    provider = SecretsProvider(StaticMasterKeyProvider({1: os.urandom(32)}))
    payload = {"api_key": "super-secret-value", "nested": {"ok": True}}
    env = provider.encrypt_json(payload, aad="acct:1:api_key")

    # Ensure ciphertext JSON does not contain plaintext.
    raw_env = env.to_json()
    assert "super-secret-value" not in raw_env

    reloaded = SecretEnvelope.from_json(raw_env)
    assert provider.decrypt_json(reloaded, expected_aad="acct:1:api_key") == payload

    # Wrong AAD must fail.
    with pytest.raises(CryptoError):
        provider.decrypt_json(reloaded, expected_aad="acct:2:api_key")


def test_key_version_rotation() -> None:
    k1 = os.urandom(32)
    k2 = os.urandom(32)
    p1 = SecretsProvider(StaticMasterKeyProvider({1: k1}, current_version=1))
    env_v1 = p1.encrypt_json({"token": "abc"}, aad="acct:1:token")
    assert env_v1.key_version == 1

    p2 = SecretsProvider(StaticMasterKeyProvider({1: k1, 2: k2}, current_version=2))
    assert p2.decrypt_json(env_v1, expected_aad="acct:1:token") == {"token": "abc"}

    env_v2 = p2.re_encrypt(env_v1, expected_aad="acct:1:token")
    assert env_v2.key_version == 2
    p2_only = SecretsProvider(StaticMasterKeyProvider({2: k2}, current_version=2))
    assert p2_only.decrypt_json(env_v2, expected_aad="acct:1:token") == {"token": "abc"}


def test_passphrase_bundle_roundtrip() -> None:
    data = {"schema_version": 1, "accounts": [{"label": "team-a", "secret": "xyz"}]}
    bundle = PassphraseBundleCrypto.encrypt_bundle(data, "correct-horse-battery")
    assert "xyz" not in bundle
    assert PassphraseBundleCrypto.decrypt_bundle(bundle, "correct-horse-battery") == data

    with pytest.raises(CryptoError):
        PassphraseBundleCrypto.decrypt_bundle(bundle, "wrong-passphrase")

    with pytest.raises(CryptoError):
        PassphraseBundleCrypto.encrypt_bundle(data, "short")


def test_redacted_secret_never_leaks() -> None:
    sec = RedactedSecret("my-password-123")
    assert str(sec) == "<REDACTED>"
    assert repr(sec) == "<REDACTED>"
    assert "my-password-123" not in f"{sec}"
    assert sec.reveal() == "my-password-123"
