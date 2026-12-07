"""Open-source public API client and MCP stdio server for Waterbear Microscope."""

from .client import (
    BASE_URL,
    CAPTURE_SIZE,
    VerifiedCapture,
    WaterbearClient,
    WaterbearError,
    redact_key,
    verify_capture_payload,
    verify_jpeg_bytes,
    verify_jpeg_file,
)

__all__ = [
    "BASE_URL",
    "CAPTURE_SIZE",
    "VerifiedCapture",
    "WaterbearClient",
    "WaterbearError",
    "redact_key",
    "verify_capture_payload",
    "verify_jpeg_bytes",
    "verify_jpeg_file",
    "__version__",
]

__version__ = "0.1.0"
