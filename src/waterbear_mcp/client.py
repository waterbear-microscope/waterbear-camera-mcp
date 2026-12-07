"""Lightweight public API client for Waterbear Microscope control."""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import os
import re
import struct
import time
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

BASE_URL = "https://shuixiongjing.com/api/control/"
CAPTURE_SIZE = (2592, 1944)
DEFAULT_USER_AGENT = "WaterbearCameraMCP/0.1.0"
KEY_PATTERN = re.compile(r"m0k_[A-Za-z0-9_-]+")
RETRYABLE_LEAVE_CODES = frozenset({502, 503, 504})

logger = logging.getLogger("waterbear_mcp")


def redact_key(text: str) -> str:
    """Mask any Waterbear Agent key tokens in logs or error messages."""
    if not text:
        return text
    return KEY_PATTERN.sub("m0k_***REDACTED***", text)


class _KeyRedactingFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        if isinstance(record.msg, str):
            record.msg = redact_key(record.msg)
        if record.args:
            record.args = tuple(
                redact_key(arg) if isinstance(arg, str) else arg
                for arg in record.args
            )
        return True


if not any(isinstance(f, _KeyRedactingFilter) for f in logger.filters):
    logger.addFilter(_KeyRedactingFilter())


class WaterbearError(Exception):
    """Raised when an API call, lease state, or verification fails."""

    def __init__(
        self,
        message: str,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
        retry_after: int | None = None,
    ) -> None:
        super().__init__(redact_key(message))
        self.status_code = status_code
        self.error_code = error_code
        self.retry_after = retry_after


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


@dataclass(frozen=True)
class VerifiedCapture:
    """Result of decoding and verifying a 5MP original JPEG capture."""

    jpeg_bytes: bytes
    sha256: str
    width: int
    height: int
    raw_response: dict[str, Any]


def _jpeg_dimensions_from_bytes(data: bytes) -> tuple[int, int]:
    """Read JPEG width and height via Pillow if available, else SOF marker scan."""
    try:
        from PIL import Image

        with Image.open(BytesIO(data)) as image:
            if image.format != "JPEG":
                raise WaterbearError(f"Expected JPEG image, got {image.format!r}.")
            size = image.size
            image.verify()
        return int(size[0]), int(size[1])
    except ImportError:
        pass
    except WaterbearError:
        raise
    except Exception as exc:
        raise WaterbearError(f"Invalid JPEG payload: {exc}") from None

    if len(data) < 4 or data[:2] != b"\xff\xd8":
        raise WaterbearError("Invalid JPEG header.")
    idx = 2
    sof_markers = {
        0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
        0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
    }
    while idx + 3 < len(data):
        if data[idx] != 0xFF:
            idx += 1
            continue
        while idx < len(data) and data[idx] == 0xFF:
            idx += 1
        if idx >= len(data):
            break
        marker = data[idx]
        idx += 1
        if marker in (0xD8, 0xD9, 0x00) or (0xD0 <= marker <= 0xD7):
            continue
        if idx + 2 > len(data):
            break
        seg_len = struct.unpack(">H", data[idx : idx + 2])[0]
        if seg_len < 2 or idx + seg_len > len(data):
            break
        if marker in sof_markers and seg_len >= 7:
            height, width = struct.unpack(">HH", data[idx + 3 : idx + 7])
            return width, height
        idx += seg_len
    raise WaterbearError("Could not determine JPEG dimensions.")


def verify_jpeg_bytes(
    data: bytes,
    *,
    expected_sha256: str | None = None,
    expected_size: tuple[int, int] = CAPTURE_SIZE,
) -> tuple[str, int, int]:
    """Verify JPEG bytes against expected dimensions and optional SHA-256."""
    width, height = _jpeg_dimensions_from_bytes(data)
    if (width, height) != expected_size:
        raise WaterbearError(
            f"Capture is not {expected_size[0]}x{expected_size[1]} JPEG "
            f"(got {width}x{height})."
        )
    digest = hashlib.sha256(data).hexdigest()
    if expected_sha256 is not None:
        normalized = expected_sha256.strip().lower()
        if digest != normalized:
            raise WaterbearError(
                f"Capture checksum mismatch: expected {normalized}, got {digest}."
            )
    return digest, width, height


def verify_jpeg_file(
    path: str | Path,
    *,
    expected_sha256: str | None = None,
    expected_size: tuple[int, int] = CAPTURE_SIZE,
) -> tuple[str, int, int, int]:
    """Verify a local JPEG file on disk. Returns (sha256, width, height, nbytes)."""
    file_path = Path(path)
    data = file_path.read_bytes()
    digest, width, height = verify_jpeg_bytes(
        data,
        expected_sha256=expected_sha256,
        expected_size=expected_size,
    )
    return digest, width, height, len(data)


def verify_capture_payload(payload: dict[str, Any]) -> VerifiedCapture:
    """Strictly decode Base64 content and verify SHA-256 + 2592x1944 JPEG."""
    content = payload.get("content")
    expected_sha256 = payload.get("sha256")
    if not isinstance(content, str) or not content:
        raise WaterbearError("Capture response missing base64 'content'.")
    if not isinstance(expected_sha256, str) or not re.fullmatch(
        r"[0-9a-fA-F]{64}", expected_sha256.strip()
    ):
        raise WaterbearError("Capture response missing valid 64-char hex 'sha256'.")
    try:
        jpeg_bytes = base64.b64decode(content, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise WaterbearError(f"Capture 'content' is not valid strict Base64: {exc}") from None

    digest, width, height = verify_jpeg_bytes(
        jpeg_bytes,
        expected_sha256=expected_sha256,
        expected_size=CAPTURE_SIZE,
    )
    return VerifiedCapture(
        jpeg_bytes=jpeg_bytes,
        sha256=digest,
        width=width,
        height=height,
        raw_response=payload,
    )


class WaterbearClient:
    """Synchronous client for https://shuixiongjing.com/api/control/."""

    def __init__(
        self,
        api_key: str | None = None,
        *,
        base_url: str = BASE_URL,
        user_agent: str = DEFAULT_USER_AGENT,
        timeout: float = 20.0,
        transport: Callable[[Request, float], dict[str, Any]] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        raw_key = api_key if api_key is not None else os.environ.get("WATERBEAR_AGENT_KEY", "")
        if not KEY_PATTERN.fullmatch(raw_key):
            raise WaterbearError(
                "Missing or invalid WATERBEAR_AGENT_KEY (expected format m0k_...)."
            )
        self._api_key = raw_key
        self.base_url = base_url if base_url.endswith("/") else f"{base_url}/"
        self.user_agent = user_agent
        self.timeout = timeout
        self._transport = transport or self._default_transport
        self._sleep = sleep_fn

    def _default_transport(self, request: Request, timeout: float) -> dict[str, Any]:
        opener = build_opener(_NoRedirect())
        with opener.open(request, timeout=timeout) as reply:
            data = json.load(reply)
        if not isinstance(data, dict):
            raise WaterbearError("Unexpected non-object JSON response from API.")
        return data

    def call(
        self,
        path: str,
        payload: dict[str, Any] | None = None,
        *,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        """Send a GET (payload=None) or POST (payload=dict) request to /api/control/."""
        clean_path = path.lstrip("/")
        url = self.base_url + clean_path
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "User-Agent": self.user_agent,
            "Content-Type": "application/json",
        }
        data = None if payload is None else json.dumps(payload).encode("utf-8")
        request = Request(url, headers=headers, data=data)
        req_timeout = self.timeout if timeout is None else timeout
        logger.debug("Calling %s", clean_path)
        try:
            result = self._transport(request, req_timeout)
        except HTTPError as error:
            retry_after: int | None = None
            error_code: str | None = None
            detail = ""
            try:
                raw_retry = error.headers.get("Retry-After", "") if error.headers else ""
                if re.fullmatch(r"[0-9]{1,7}", str(raw_retry).strip()):
                    retry_after = int(str(raw_retry).strip())
                body_bytes = error.read()
                if body_bytes:
                    parsed = json.loads(body_bytes.decode("utf-8", errors="replace"))
                    if isinstance(parsed, dict):
                        error_code = parsed.get("code") or parsed.get("error")
                        detail = str(parsed.get("message") or parsed.get("detail") or "")
            except Exception:
                pass
            finally:
                error.close()

            hint = f" ({error_code})" if error_code else ""
            if error.code == 429 and retry_after is not None:
                hint += f"; retry after {retry_after}s"
            if detail:
                hint += f": {detail}"
            raise WaterbearError(
                f"{clean_path}: HTTP {error.code}{hint}",
                status_code=error.code,
                error_code=error_code,
                retry_after=retry_after,
            ) from None
        except (URLError, TimeoutError, ConnectionError, OSError, ValueError) as exc:
            raise WaterbearError(f"{clean_path}: request failed ({exc})") from None

        if not isinstance(result, dict):
            raise WaterbearError(f"{clean_path}: invalid JSON response shape.")
        return result

    def status(self) -> dict[str, Any]:
        """GET /api/control/status."""
        return self.call("status")

    def join_queue(self) -> dict[str, Any]:
        """POST /api/control/queue with action='join'."""
        return self.call("queue", {"action": "join"})

    def queue_status(self) -> dict[str, Any]:
        """POST /api/control/queue with action='status'."""
        return self.call("queue", {"action": "status"})

    def wait_for_active_turn(
        self,
        *,
        timeout: float = 90.0,
        poll_interval: float = 1.0,
    ) -> dict[str, Any]:
        """Join the queue and wait until phase == 'active' or timeout."""
        turn = self.join_queue()
        deadline = time.monotonic() + timeout
        while turn.get("phase") == "queued" and time.monotonic() < deadline:
            self._sleep(poll_interval)
            turn = self.queue_status()
        if turn.get("phase") != "active":
            raise WaterbearError(
                f"Did not acquire active turn (phase={turn.get('phase')!r})."
            )
        return turn

    def leave_queue(self) -> dict[str, Any]:
        """POST /api/control/queue with action='leave', retrying once on 502/503/504 or transient I/O."""
        for attempt in range(2):
            try:
                result = self.call("queue", {"action": "leave"}, timeout=17.0)
            except WaterbearError as exc:
                is_retryable_http = exc.status_code in RETRYABLE_LEAVE_CODES
                is_transient_io = exc.status_code is None and "request failed" in str(exc)
                if attempt == 1 or not (is_retryable_http or is_transient_io):
                    raise
            else:
                if result.get("phase") != "idle":
                    raise WaterbearError(
                        f"Release was not confirmed (phase={result.get('phase')!r})."
                    )
                return result
            self._sleep(0.25)
        raise WaterbearError("Release failed after retry.")

    def set_parameter(self, name: str, value: int) -> dict[str, Any]:
        """POST /api/control/parameter to update gain or exposure_time_absolute."""
        if not name or not isinstance(name, str):
            raise WaterbearError("Parameter name must be a non-empty string.")
        if type(value) is not int:
            raise WaterbearError("Parameter value must be an integer.")
        result = self.call("parameter", {"name": name, "value": value})
        controls = result.get("controls")
        if isinstance(controls, dict) and name in controls and controls[name] != value:
            raise WaterbearError(
                f"Parameter {name!r} readback mismatch: expected {value}, got {controls[name]!r}."
            )
        return result

    def capture(self, *, verify: bool = True) -> VerifiedCapture | dict[str, Any]:
        """POST /api/control/capture {} and optionally verify Base64, SHA-256, and 2592x1944 JPEG."""
        payload = self.call("capture", {})
        if verify:
            return verify_capture_payload(payload)
        return payload

    @staticmethod
    def get_control_spec(status_payload: dict[str, Any], name: str) -> dict[str, Any] | None:
        """Extract a control spec entry by name from a status response."""
        specs = status_payload.get("control_specs")
        if not isinstance(specs, list):
            return None
        for entry in specs:
            if isinstance(entry, dict) and entry.get("name") == name:
                return entry
        return None
