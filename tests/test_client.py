"""Mocked unit and security regression tests for waterbear_mcp.client."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import math
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from waterbear_mcp.client import (
    MAX_CAPTURE_B64_CHARS,
    MAX_ERROR_BYTES,
    MAX_JPEG_BYTES,
    MAX_JSON_BYTES,
    NoRedirectHandler,
    WaterbearClient,
    WaterbearError,
    redact_key,
    validate_sha256_hex,
    validate_timeout_seconds,
    verify_capture_payload,
    verify_jpeg_file,
)

SAMPLE_JPEG = REPO_ROOT / "examples" / "samples" / "verified-5mp-sample.jpg"
SKILL_MD = REPO_ROOT / "SKILL.md"
FAKE_KEY = "m0k_test_mock_token_1234567890"


def _http_error(
    code: int,
    body: bytes | dict | None = None,
    headers: dict | None = None,
) -> HTTPError:
    if body is None:
        raw = b""
    elif isinstance(body, bytes):
        raw = body
    else:
        raw = json.dumps(body).encode("utf-8")
    return HTTPError(
        url="https://shuixiongjing.com/api/control/queue",
        code=code,
        msg=f"HTTP {code}",
        hdrs=headers or {},
        fp=io.BytesIO(raw),
    )


class WaterbearClientTests(unittest.TestCase):
    def test_missing_or_invalid_key_rejected_without_leak(self) -> None:
        with self.assertRaises(WaterbearError) as ctx:
            WaterbearClient(api_key="invalid_secret_key")
        self.assertNotIn("invalid_secret_key", str(ctx.exception))

    def test_key_redaction_in_logs_errors_and_error_codes(self) -> None:
        self.assertEqual(
            redact_key(f"Bearer {FAKE_KEY} failed"),
            "Bearer m0k_***REDACTED*** failed",
        )
        err = WaterbearError(
            f"Error with {FAKE_KEY}",
            error_code=f"BAD_{FAKE_KEY}",
        )
        self.assertNotIn(FAKE_KEY, str(err))
        self.assertNotIn(FAKE_KEY, err.error_code or "")

        logger = logging.getLogger("waterbear_mcp.test")
        logger.setLevel(logging.DEBUG)
        stream = io.StringIO()
        handler = logging.StreamHandler(stream)
        for flt in logging.getLogger("waterbear_mcp").filters:
            handler.addFilter(flt)
        logger.addHandler(handler)
        try:
            logger.info("Using key %s", FAKE_KEY)
        finally:
            logger.removeHandler(handler)
        self.assertNotIn(FAKE_KEY, stream.getvalue())
        self.assertIn("m0k_***REDACTED***", stream.getvalue())

    def test_base_url_security_policies(self) -> None:
        # Reject plaintext http to non-localhost even if explicitly allowed
        with self.assertRaises(WaterbearError):
            WaterbearClient(
                api_key=FAKE_KEY,
                base_url="http://shuixiongjing.com/api/control/",
                allow_insecure_localhost=True,
            )
        # Reject plaintext http to localhost without explicit opt-in
        with self.assertRaises(WaterbearError):
            WaterbearClient(
                api_key=FAKE_KEY,
                base_url="http://127.0.0.1:8080/api/control/",
            )
        # Allow localhost http only with explicit opt-in
        local_client = WaterbearClient(
            api_key=FAKE_KEY,
            base_url="http://127.0.0.1:8080/api/control/",
            allow_insecure_localhost=True,
        )
        self.assertTrue(local_client.base_url.startswith("http://127.0.0.1:8080/"))

        # Reject embedded credentials
        with self.assertRaises(WaterbearError):
            WaterbearClient(
                api_key=FAKE_KEY,
                base_url="https://user:pass@shuixiongjing.com/api/control/",
            )
        # Reject empty host
        with self.assertRaises(WaterbearError):
            WaterbearClient(api_key=FAKE_KEY, base_url="https:///api/control/")
        # Reject untrusted host unless explicitly listed
        with self.assertRaises(WaterbearError):
            WaterbearClient(
                api_key=FAKE_KEY,
                base_url="https://untrusted.example.com/api/control/",
            )
        trusted = WaterbearClient(
            api_key=FAKE_KEY,
            base_url="https://trusted.example.com/api/control/",
            allowed_hosts={"trusted.example.com"},
        )
        self.assertIn("trusted.example.com", trusted.base_url)

    def test_status_and_parameter_update_mock(self) -> None:
        calls: list[tuple[str, dict | None]] = []

        def fake_transport(request, timeout):
            path = request.full_url.rsplit("/", 1)[-1]
            payload = None if request.data is None else json.loads(request.data.decode("utf-8"))
            calls.append((path, payload))
            self.assertEqual(request.headers["Authorization"], f"Bearer {FAKE_KEY}")
            if path == "status":
                return {
                    "state": "READY",
                    "controls": {"gain": 100},
                    "control_specs": [{"name": "gain", "min": 0, "max": 100, "step": 1}],
                }
            if path == "parameter":
                return {"controls": {"gain": payload["value"]}}
            raise AssertionError(f"Unexpected path: {path}")

        client = WaterbearClient(api_key=FAKE_KEY, transport=fake_transport)
        st = client.status()
        self.assertEqual(st["state"], "READY")
        spec = client.get_control_spec(st, "gain")
        self.assertEqual(spec["max"], 100)

        upd = client.set_parameter("gain", 0)
        self.assertEqual(upd["controls"]["gain"], 0)
        self.assertEqual(calls, [("status", None), ("parameter", {"name": "gain", "value": 0})])

    def test_join_poll_and_leave_with_503_retry(self) -> None:
        actions: list[str] = []
        leave_attempts = 0
        sleeps: list[float] = []

        def fake_transport(request, timeout):
            nonlocal leave_attempts
            payload = json.loads(request.data.decode("utf-8"))
            action = payload["action"]
            actions.append(action)
            if action == "join":
                return {"phase": "queued"}
            if action == "status":
                return {"phase": "active"}
            if action == "leave":
                leave_attempts += 1
                if leave_attempts == 1:
                    raise _http_error(503, {"code": "TEMPORARY_UNAVAILABLE"})
                return {"phase": "idle"}
            raise AssertionError(f"Unexpected action: {action}")

        client = WaterbearClient(
            api_key=FAKE_KEY,
            transport=fake_transport,
            sleep_fn=sleeps.append,
        )
        turn = client.wait_for_active_turn(timeout=10.0, poll_interval=0.1)
        self.assertEqual(turn["phase"], "active")

        released = client.leave_queue()
        self.assertEqual(released["phase"], "idle")
        self.assertEqual(leave_attempts, 2)
        self.assertEqual(actions, ["join", "status", "leave", "leave"])
        self.assertEqual(sleeps, [0.1, 0.25])

    def test_non_finite_and_invalid_timeouts_rejected(self) -> None:
        client = WaterbearClient(api_key=FAKE_KEY, transport=lambda _r, _t: {"phase": "active"})
        for bad in (True, False, float("nan"), float("inf"), float("-inf"), 0, -5, 181.0):
            with self.assertRaises(WaterbearError):
                validate_timeout_seconds(bad)
            with self.assertRaises(WaterbearError):
                client.wait_for_active_turn(timeout=bad)

    def test_upstream_response_and_error_size_limits(self) -> None:
        class OversizedReply:
            def __init__(self, payload: bytes) -> None:
                self._buf = io.BytesIO(payload)

            def read(self, n: int = -1) -> bytes:
                return self._buf.read(n)

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        class FakeOpener:
            def __init__(self, reply_bytes: bytes) -> None:
                self._bytes = reply_bytes

            def open(self, request, timeout=20):
                return OversizedReply(self._bytes)

        client = WaterbearClient(api_key=FAKE_KEY)
        oversized_json = b"{" + (b" " * (MAX_JSON_BYTES + 10)) + b"}"
        with patch("waterbear_mcp.client.build_opener", return_value=FakeOpener(oversized_json)):
            with self.assertRaises(WaterbearError) as ctx:
                client.status()
            self.assertIn("exceeded maximum size", str(ctx.exception))

        # Oversized HTTP error body must also be bounded and rejected
        def err_transport(_req, _timeout):
            raise _http_error(500, b"x" * (MAX_ERROR_BYTES + 64))

        err_client = WaterbearClient(api_key=FAKE_KEY, transport=err_transport)
        with self.assertRaises(WaterbearError) as ctx2:
            err_client.status()
        self.assertIn("error body exceeded", str(ctx2.exception))

        # Oversized Base64 string rejected before decode
        with self.assertRaises(WaterbearError):
            verify_capture_payload(
                {
                    "content": "A" * (MAX_CAPTURE_B64_CHARS + 4),
                    "sha256": "0" * 64,
                }
            )

    def test_strict_base64_and_sha256_verification(self) -> None:
        jpeg_bytes = SAMPLE_JPEG.read_bytes()
        digest = hashlib.sha256(jpeg_bytes).hexdigest()
        b64 = base64.b64encode(jpeg_bytes).decode("ascii")

        verified = verify_capture_payload({"content": b64, "sha256": digest})
        self.assertEqual((verified.width, verified.height), (2592, 1944))
        self.assertEqual(verified.sha256, digest)

        # Reject invalid Base64 characters
        with self.assertRaises(WaterbearError):
            verify_capture_payload({"content": "not!valid!base64!", "sha256": digest})

        # Reject SHA-256 mismatch
        bad_digest = ("0" if digest[0] != "0" else "1") + digest[1:]
        with self.assertRaises(WaterbearError):
            verify_capture_payload({"content": b64, "sha256": bad_digest})

        # Reject malformed sha256 without echoing raw user input
        secret_input = "not-a-hash-m0k_secret_token"
        with self.assertRaises(WaterbearError) as ctx:
            validate_sha256_hex(secret_input)
        self.assertNotIn(secret_input, str(ctx.exception))

    def test_verify_jpeg_file_rejects_symlink_fifo_and_oversized(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            symlink_path = tmp / "link.jpg"
            symlink_path.symlink_to(SAMPLE_JPEG)
            with self.assertRaises(WaterbearError):
                verify_jpeg_file(symlink_path)

            fifo_path = tmp / "pipe.jpg"
            os.mkfifo(fifo_path)
            with self.assertRaises(WaterbearError):
                verify_jpeg_file(fifo_path)

            huge_path = tmp / "huge.jpg"
            with open(huge_path, "wb") as f:
                f.truncate(MAX_JPEG_BYTES + 1)
            with self.assertRaises(WaterbearError):
                verify_jpeg_file(huge_path)

    def test_skill_md_example_rejects_redirects(self) -> None:
        skill_text = SKILL_MD.read_text(encoding="utf-8")
        self.assertIn("NoRedirectHandler", skill_text)
        self.assertIn("HTTPRedirectHandler", skill_text)
        self.assertIn("read(max_bytes + 1)", skill_text)

        # Extract NoRedirectHandler from SKILL.md and verify it drops 301/302/303/307/308
        match = re.search(
            r"class NoRedirectHandler\(HTTPRedirectHandler\):.*?(?=\n\nbase =)",
            skill_text,
            re.DOTALL,
        )
        self.assertIsNotNone(match)
        namespace: dict = {}
        exec(
            "from urllib.request import HTTPRedirectHandler\n" + match.group(0),
            namespace,
        )
        skill_handler = namespace["NoRedirectHandler"]()
        req = Request("https://shuixiongjing.com/api/control/status")
        for code in (301, 302, 303, 307, 308):
            self.assertIsNone(
                skill_handler.redirect_request(
                    req, io.BytesIO(), code, "Redirect", {}, "https://evil.example/"
                )
            )
            self.assertIsNone(
                NoRedirectHandler().redirect_request(
                    req, io.BytesIO(), code, "Redirect", {}, "https://evil.example/"
                )
            )


if __name__ == "__main__":
    unittest.main()
