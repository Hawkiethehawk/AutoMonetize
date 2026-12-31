"""Structured error taxonomy and deterministic CLI exit codes."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

# Deterministic CLI exit codes (see docs/architecture-v2.md)
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_WAITING_HUMAN = 10
EXIT_IN_PROGRESS = 12
EXIT_VALIDATION_BLOCKED = 20
EXIT_UNCERTAIN = 30


class ExternalBlockerKind(StrEnum):
    """Objective external blockers that require scoped human intervention."""

    ADMOB_MANUAL_UNITS = "admob_manual_units"
    BIGO_APP_REVIEW = "bigo_app_review"
    LIFTOFF_APP_ADS_TXT = "liftoff_app_ads_txt"
    LIFTOFF_OKTA_OTP = "liftoff_okta_otp"
    PANGLE_CAPTCHA = "pangle_captcha"
    TOOLS_FEISHU_QR = "tools_feishu_qr"
    BROWSER_MANUAL_REQUIRED = "browser_manual_required"
    CREDENTIAL_INVALID = "credential_invalid"
    PLATFORM_QUOTA_EXCEEDED = "platform_quota_exceeded"


class AumoError(Exception):
    """Base error with machine-readable code and deterministic exit code."""

    exit_code: int = EXIT_ERROR
    error_code: str = "internal_error"

    def __init__(
        self,
        message: str,
        *,
        error_code: str | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.message = message
        if error_code is not None:
            self.error_code = error_code
        self.details: dict[str, Any] = dict(details or {})

    def to_dict(self) -> dict[str, Any]:
        return {
            "error_code": self.error_code,
            "message": self.message,
            "details": self.details,
        }


class ValidationBlockedError(AumoError):
    """Raised when a pre-write guard or contract validation blocks execution."""

    exit_code = EXIT_VALIDATION_BLOCKED
    error_code = "validation_blocked"


class WriteDisabledError(ValidationBlockedError):
    """Raised when a mutating operation is attempted while write policy is disabled."""

    error_code = "write_disabled"


class UncertainStateError(AumoError):
    """Raised when a dispatched write times out or returns ambiguous status.

    Callers MUST reconcile read-only and NEVER replay the mutating request.
    """

    exit_code = EXIT_UNCERTAIN
    error_code = "uncertain_state"


class ExternalBlockerError(AumoError):
    """Raised when a single account/platform hits an objective human-only gate."""

    exit_code = EXIT_WAITING_HUMAN
    error_code = "external_blocker"

    def __init__(
        self,
        kind: ExternalBlockerKind,
        message: str,
        *,
        platform: str | None = None,
        account_id: int | None = None,
        details: dict[str, Any] | None = None,
    ) -> None:
        payload = dict(details or {})
        payload["blocker_kind"] = kind.value
        if platform is not None:
            payload["platform"] = platform
        if account_id is not None:
            payload["account_id"] = account_id
        super().__init__(message, error_code=kind.value, details=payload)
        self.kind = kind
        self.platform = platform
        self.account_id = account_id


class CryptoError(AumoError):
    """Raised on secret encryption/decryption or master key provider errors."""

    exit_code = EXIT_ERROR
    error_code = "crypto_error"


class AuthError(AumoError):
    """Raised on authentication failures that cannot be silently recovered."""

    exit_code = EXIT_WAITING_HUMAN
    error_code = "auth_error"


class NotFoundError(AumoError):
    """Raised when a requested local entity does not exist."""

    exit_code = EXIT_VALIDATION_BLOCKED
    error_code = "not_found"


class ConflictError(AumoError):
    """Raised on unique constraint or state conflict."""

    exit_code = EXIT_VALIDATION_BLOCKED
    error_code = "conflict"
