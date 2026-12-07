"""Open-source public API client and MCP stdio server for Waterbear Microscope."""

from __future__ import annotations

from .client import (
    BASE_URL,
    CAPTURE_SIZE,
    DEFAULT_ALLOWED_HOSTS,
    MAX_CAPTURE_B64_CHARS,
    MAX_CAPTURE_JSON_BYTES,
    MAX_ERROR_BYTES,
    MAX_JPEG_BYTES,
    MAX_JSON_BYTES,
    VerifiedCapture,
    WaterbearClient,
    WaterbearError,
    read_regular_file_bounded,
    redact_key,
    validate_sha256_hex,
    validate_timeout_seconds,
    verify_capture_payload,
    verify_jpeg_bytes,
    verify_jpeg_file,
)

__all__ = [
    "BASE_URL",
    "CAPTURE_SIZE",
    "DEFAULT_ALLOWED_HOSTS",
    "MAX_CAPTURE_B64_CHARS",
    "MAX_CAPTURE_JSON_BYTES",
    "MAX_ERROR_BYTES",
    "MAX_JPEG_BYTES",
    "MAX_JSON_BYTES",
    "VerifiedCapture",
    "WaterbearClient",
    "WaterbearError",
    "read_regular_file_bounded",
    "redact_key",
    "validate_sha256_hex",
    "validate_timeout_seconds",
    "verify_capture_payload",
    "verify_jpeg_bytes",
    "verify_jpeg_file",
    "__version__",
]

__version__ = "0.1.0"
