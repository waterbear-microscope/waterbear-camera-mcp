"""Mocked unit tests for waterbear_mcp.client (zero live microscope calls)."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import unittest
from pathlib import Path
from urllib.error import HTTPError

from waterbear_mcp.client import (
    WaterbearClient,
    WaterbearError,
    redact_key,
    verify_capture_payload,
)

SAMPLE_JPEG = (
    Path(__file__).resolve().parent.parent
    / "examples"
    / "samples"
    / "verified-5mp-sample.jpg"
)
FAKE_KEY = "m0k_test_mock_token_1234567890"


def _http_error(code: int, body: dict | None = None, headers: dict | None = None) -> HTTPError:
    raw = b"" if body is None else json.dumps(body).encode("utf-8")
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

    def test_key_redaction_in_logs_and_errors(self) -> None:
        self.assertEqual(
            redact_key(f"Bearer {FAKE_KEY} failed"),
            "Bearer m0k_***REDACTED*** failed",
        )
        err = WaterbearError(f"Error with {FAKE_KEY}")
        self.assertNotIn(FAKE_KEY, str(err))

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


if __name__ == "__main__":
    unittest.main()
