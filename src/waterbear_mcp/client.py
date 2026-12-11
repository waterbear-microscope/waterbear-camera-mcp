"""Lightweight public API client for Waterbear Microscope control."""

from __future__ import annotations

import base64
import binascii
import hashlib
import inspect
import json
import logging
import math
import os
import re
import stat
import struct
import time
from dataclasses import dataclass
from io import BytesIO
from pathlib import Path
from typing import Any, Callable, Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

BASE_URL = "https://shuixiongjing.com/api/control/"
CAPTURE_SIZE = (2592, 1944)
DEFAULT_USER_AGENT = "WaterbearCameraMCP/0.1.1"
DEFAULT_ALLOWED_HOSTS = frozenset({"shuixiongjing.com"})
LOCALHOST_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_CAPTURE_JSON_BYTES = 24 * 1024 * 1024
MAX_ERROR_BYTES = 64 * 1024
MAX_JPEG_BYTES = 16 * 1024 * 1024
MAX_CAPTURE_B64_CHARS = ((MAX_JPEG_BYTES + 2) // 3) * 4

KEY_PATTERN = re.compile(r"m0k_[A-Za-z0-9_-]+")
SHA256_HEX_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")
RETRYABLE_LEAVE_CODES = frozenset({502, 503, 504})

logger = logging.getLogger("waterbear_mcp")


def redact_key(text: str) -> str:
    """Mask any Waterbear Agent key tokens in logs or error messages."""
    if not text:
        return text
    return KEY_PATTERN.sub("m0k_***REDACTED***", text)


def _sanitize_text(text: str, *, max_len: int = 512) -> str:
    """Redact credentials, strip control chars, and bound message length."""
    cleaned = redact_key(text)
    cleaned = "".join(ch if ch == " " or (ord(ch) >= 32 and ord(ch) != 127) else " " for ch in cleaned)
    if len(cleaned) > max_len:
        return cleaned[: max_len - 3] + "..."
    return cleaned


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
        super().__init__(_sanitize_text(message))
        self.status_code = status_code
        self.error_code = _sanitize_text(error_code, max_len=64) if isinstance(error_code, str) else None
        self.retry_after = retry_after


class NoRedirectHandler(HTTPRedirectHandler):
    """Reject all HTTP redirects (301/302/303/307/308) so Authorization is never forwarded."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_NoRedirect = NoRedirectHandler


def validate_sha256_hex(value: Any) -> str:
    """Validate that value is an exact 64-char hex string without echoing raw input on error."""
    if not isinstance(value, str) or not SHA256_HEX_PATTERN.fullmatch(value):
        raise WaterbearError(
            "Invalid SHA-256 digest: expected a 64-character hexadecimal string."
        )
    return value.lower()


def validate_timeout_seconds(
    value: Any,
    *,
    name: str = "timeout_seconds",
    minimum: float = 1.0,
    maximum: float = 180.0,
) -> float:
    """Validate finite numeric timeout/wait seconds within [minimum, maximum]."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise WaterbearError(f"{name} must be a finite number between {minimum} and {maximum}.")
    num = float(value)
    if not math.isfinite(num) or num < minimum or num > maximum:
        raise WaterbearError(f"{name} must be a finite number between {minimum} and {maximum}.")
    return num


def _validate_base_url(
    base_url: str,
    *,
    allowed_hosts: Iterable[str] | None = None,
    allow_insecure_localhost: bool = False,
) -> str:
    if not isinstance(base_url, str) or not base_url.strip():
        raise WaterbearError("Invalid base_url: must be a non-empty URL.")
    parsed = urlsplit(base_url.strip())
    if parsed.username is not None or parsed.password is not None:
        raise WaterbearError("Invalid base_url: embedded credentials are forbidden.")
    if parsed.query or parsed.fragment:
        raise WaterbearError("Invalid base_url: query and fragment are not permitted.")
    hostname = (parsed.hostname or "").lower()
    if not hostname:
        raise WaterbearError("Invalid base_url: missing hostname.")

    scheme = parsed.scheme.lower()
    if scheme == "https":
        pass
    elif scheme == "http":
        if not (allow_insecure_localhost and hostname in LOCALHOST_HOSTS):
            raise WaterbearError(
                "Insecure http:// base_url is forbidden for non-localhost targets "
                "(set allow_insecure_localhost=True only for local testing)."
            )
    else:
        raise WaterbearError(f"Unsupported base_url scheme {scheme!r}; expected https.")

    if allowed_hosts is None:
        permitted = set(DEFAULT_ALLOWED_HOSTS)
        if allow_insecure_localhost:
            permitted.update(LOCALHOST_HOSTS)
    else:
        permitted = {str(h).strip().lower() for h in allowed_hosts if str(h).strip()}

    if hostname not in permitted:
        raise WaterbearError(
            f"Untrusted base_url host {hostname!r}; pass allowed_hosts explicitly if intended."
        )

    normalized = base_url.strip()
    return normalized if normalized.endswith("/") else f"{normalized}/"


def read_regular_file_bounded(
    path: str | Path,
    *,
    max_bytes: int = MAX_JPEG_BYTES,
) -> bytes:
    """Safely read a regular non-symlink file with strict upper byte bounds."""
    file_path = Path(path)
    try:
        st_l = os.lstat(file_path)
    except OSError as exc:
        raise WaterbearError(f"Cannot inspect file: {exc}") from None

    if stat.S_ISLNK(st_l.st_mode):
        raise WaterbearError("Refusing to read symbolic link.")
    if not stat.S_ISREG(st_l.st_mode):
        raise WaterbearError("Refusing to read non-regular file (directory, FIFO, device, or socket).")
    if st_l.st_size > max_bytes:
        raise WaterbearError(f"File exceeds maximum allowed size ({max_bytes} bytes).")

    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    try:
        fd = os.open(file_path, open_flags)
    except OSError as exc:
        raise WaterbearError(f"Cannot open file safely: {exc}") from None

    try:
        st_f = os.fstat(fd)
        if not stat.S_ISREG(st_f.st_mode):
            raise WaterbearError("Refusing to read non-regular file.")
        if (st_l.st_dev, st_l.st_ino) != (st_f.st_dev, st_f.st_ino):
            raise WaterbearError("File changed during open; aborting read.")
        if st_f.st_size > max_bytes:
            raise WaterbearError(f"File exceeds maximum allowed size ({max_bytes} bytes).")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            data = handle.read(max_bytes + 1)
    finally:
        if fd >= 0:
            os.close(fd)

    if len(data) > max_bytes:
        raise WaterbearError(f"File exceeds maximum allowed size ({max_bytes} bytes).")
    return data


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
    """Verify JPEG bytes against size bounds, expected dimensions, and optional SHA-256."""
    if len(data) > MAX_JPEG_BYTES:
        raise WaterbearError(f"JPEG payload exceeds maximum allowed size ({MAX_JPEG_BYTES} bytes).")
    normalized_expected: str | None = None
    if expected_sha256 is not None:
        normalized_expected = validate_sha256_hex(expected_sha256)

    width, height = _jpeg_dimensions_from_bytes(data)
    if (width, height) != expected_size:
        raise WaterbearError(
            f"Capture is not {expected_size[0]}x{expected_size[1]} JPEG "
            f"(got {width}x{height})."
        )
    digest = hashlib.sha256(data).hexdigest()
    if normalized_expected is not None and digest != normalized_expected:
        raise WaterbearError(
            f"Capture checksum mismatch: expected {normalized_expected}, got {digest}."
        )
    return digest, width, height


def verify_jpeg_file(
    path: str | Path,
    *,
    expected_sha256: str | None = None,
    expected_size: tuple[int, int] = CAPTURE_SIZE,
) -> tuple[str, int, int, int]:
    """Verify a regular local JPEG file on disk with strict size limits."""
    if expected_sha256 is not None:
        validate_sha256_hex(expected_sha256)
    data = read_regular_file_bounded(path, max_bytes=MAX_JPEG_BYTES)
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
    if len(content) > MAX_CAPTURE_B64_CHARS:
        raise WaterbearError(
            f"Capture 'content' exceeds maximum Base64 length ({MAX_CAPTURE_B64_CHARS} chars)."
        )
    normalized_sha256 = validate_sha256_hex(expected_sha256)

    try:
        jpeg_bytes = base64.b64decode(content, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise WaterbearError(f"Capture 'content' is not valid strict Base64: {exc}") from None

    if len(jpeg_bytes) > MAX_JPEG_BYTES:
        raise WaterbearError(f"Decoded JPEG exceeds maximum size ({MAX_JPEG_BYTES} bytes).")

    digest, width, height = verify_jpeg_bytes(
        jpeg_bytes,
        expected_sha256=normalized_sha256,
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
        allowed_hosts: Iterable[str] | None = None,
        allow_insecure_localhost: bool = False,
        transport: Callable[..., dict[str, Any]] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
    ) -> None:
        raw_key = api_key if api_key is not None else os.environ.get("WATERBEAR_AGENT_KEY", "")
        if not KEY_PATTERN.fullmatch(raw_key):
            raise WaterbearError(
                "Missing or invalid WATERBEAR_AGENT_KEY (expected format m0k_...)."
            )
        self._api_key = raw_key
        self.base_url = _validate_base_url(
            base_url,
            allowed_hosts=allowed_hosts,
            allow_insecure_localhost=allow_insecure_localhost,
        )
        self.user_agent = user_agent
        self.timeout = validate_timeout_seconds(
            timeout, name="timeout", minimum=0.1, maximum=180.0
        )
        self._transport = transport or self._default_transport
        self._transport_arity = len(inspect.signature(self._transport).parameters)
        self._sleep = sleep_fn

    def _default_transport(
        self,
        request: Request,
        timeout: float,
        max_bytes: int = MAX_JSON_BYTES,
    ) -> dict[str, Any]:
        opener = build_opener(NoRedirectHandler())
        with opener.open(request, timeout=timeout) as reply:
            raw = reply.read(max_bytes + 1)
        if len(raw) > max_bytes:
            raise WaterbearError(
                f"Upstream response exceeded maximum size ({max_bytes} bytes)."
            )
        data = json.loads(raw.decode("utf-8"))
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
        req_timeout = (
            self.timeout
            if timeout is None
            else validate_timeout_seconds(timeout, name="timeout", minimum=0.1, maximum=180.0)
        )
        max_bytes = MAX_CAPTURE_JSON_BYTES if clean_path == "capture" else MAX_JSON_BYTES
        logger.debug("Calling %s", clean_path)
        try:
            if self._transport_arity >= 3:
                result = self._transport(request, req_timeout, max_bytes)
            else:
                result = self._transport(request, req_timeout)
        except WaterbearError:
            raise
        except HTTPError as error:
            retry_after: int | None = None
            error_code: str | None = None
            detail = ""
            oversized_error = False
            try:
                raw_retry = error.headers.get("Retry-After", "") if error.headers else ""
                if re.fullmatch(r"[0-9]{1,7}", str(raw_retry).strip()):
                    retry_after = int(str(raw_retry).strip())
                body_bytes = error.read(MAX_ERROR_BYTES + 1)
                if len(body_bytes) > MAX_ERROR_BYTES:
                    oversized_error = True
                elif body_bytes:
                    parsed = json.loads(body_bytes.decode("utf-8", errors="replace"))
                    if isinstance(parsed, dict):
                        raw_code = parsed.get("code") or parsed.get("error")
                        if isinstance(raw_code, str):
                            error_code = _sanitize_text(raw_code, max_len=64)
                        raw_detail = parsed.get("message") or parsed.get("detail") or ""
                        if raw_detail:
                            detail = _sanitize_text(str(raw_detail), max_len=256)
            except Exception:
                pass
            finally:
                error.close()

            if oversized_error:
                raise WaterbearError(
                    f"{clean_path}: HTTP {error.code} (error body exceeded {MAX_ERROR_BYTES} bytes)",
                    status_code=error.code,
                    retry_after=retry_after,
                ) from None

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
            raise WaterbearError(f"{clean_path}: request failed ({redact_key(str(exc))})") from None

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
        bounded_timeout = validate_timeout_seconds(
            timeout, name="timeout", minimum=1.0, maximum=180.0
        )
        bounded_interval = validate_timeout_seconds(
            poll_interval, name="poll_interval", minimum=0.05, maximum=30.0
        )
        turn = self.join_queue()
        deadline = time.monotonic() + bounded_timeout
        while turn.get("phase") == "queued" and time.monotonic() < deadline:
            self._sleep(bounded_interval)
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
