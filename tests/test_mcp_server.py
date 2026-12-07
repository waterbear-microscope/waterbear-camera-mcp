"""Mocked unit and security regression tests for waterbear_mcp.server and CLI."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parent.parent
for _path in (REPO_ROOT, REPO_ROOT / "src"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from examples import basic_gain_capture, verify_capture
from waterbear_mcp.client import MAX_JPEG_BYTES, WaterbearClient, WaterbearError
from waterbear_mcp.cli import main_verify
from waterbear_mcp.server import (
    MAX_JSON_DEPTH,
    MAX_STDIO_LINE_BYTES,
    StdioMCPServer,
    TOOL_DEFINITIONS,
    WaterbearToolHandlers,
    _call_tool_sanitized,
    write_capture_exclusive,
)

SAMPLE_JPEG = REPO_ROOT / "examples" / "samples" / "verified-5mp-sample.jpg"
FAKE_KEY = "m0k_test_mock_mcp_0987654321"


class MCPServerTests(unittest.TestCase):
    def _build_mock_server(
        self,
        *,
        extra_secret_field: bool = False,
        leave_fails: bool = False,
    ) -> StdioMCPServer:
        jpeg_bytes = SAMPLE_JPEG.read_bytes()
        digest = hashlib.sha256(jpeg_bytes).hexdigest()
        b64 = base64.b64encode(jpeg_bytes).decode("ascii")

        def fake_transport(request, timeout):
            path = request.full_url.rsplit("/", 1)[-1]
            payload = None if request.data is None else json.loads(request.data.decode("utf-8"))
            if path == "status":
                resp = {
                    "state": "LEASED",
                    "controls": {"gain": 100},
                    "control_specs": [{"name": "gain", "min": 0, "max": 100, "step": 1}],
                    "mode": {"width": 2592, "height": 1944, "fps": 15},
                }
                if extra_secret_field:
                    resp["debug_echo"] = f"Bearer {FAKE_KEY}"
                    resp["state_note"] = f"key={FAKE_KEY}"
                return resp
            if path == "queue":
                action = payload["action"]
                if action in ("join", "status"):
                    return {"phase": "active"}
                if action == "leave":
                    if leave_fails:
                        raise WaterbearError(f"leave failed with {FAKE_KEY}")
                    return {"phase": "idle"}
            if path == "parameter":
                return {"controls": {payload["name"]: payload["value"]}}
            if path == "capture":
                return {"content": b64, "sha256": digest}
            raise AssertionError(f"Unexpected path: {path}")

        handlers = WaterbearToolHandlers(
            client_factory=lambda: WaterbearClient(
                api_key=FAKE_KEY,
                transport=fake_transport,
                sleep_fn=lambda _s: None,
            )
        )
        return StdioMCPServer(handlers=handlers)

    def test_tools_list_and_schemas(self) -> None:
        server = self._build_mock_server()
        init_resp = server.handle_request({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        self.assertEqual(init_resp["result"]["serverInfo"]["name"], "waterbear-microscope")

        list_resp = server.handle_request({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        tools = list_resp["result"]["tools"]
        names = {tool["name"] for tool in tools}
        self.assertEqual(
            names,
            {
                "waterbear_get_status",
                "waterbear_join_queue",
                "waterbear_queue_status",
                "waterbear_leave_queue",
                "waterbear_set_parameter",
                "waterbear_capture_original",
                "waterbear_verify_jpeg",
            },
        )
        # Ensure arbitrary output_path was removed from waterbear_capture_original
        capture_tool = next(t for t in tools if t["name"] == "waterbear_capture_original")
        self.assertNotIn("output_path", capture_tool["inputSchema"]["properties"])
        self.assertIn("filename_prefix", capture_tool["inputSchema"]["properties"])
        for tool in TOOL_DEFINITIONS:
            self.assertEqual(tool["inputSchema"]["type"], "object")

    def test_full_mock_stdio_workflow_with_controlled_output_dir(self) -> None:
        server = self._build_mock_server()
        with tempfile.TemporaryDirectory() as tmpdir:
            out_dir = Path(tmpdir) / "captures"
            with patch.dict(os.environ, {"WATERBEAR_OUTPUT_DIR": str(out_dir)}):
                requests = [
                    {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "waterbear_get_status", "arguments": {}}},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "waterbear_join_queue", "arguments": {"wait": True}}},
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "waterbear_set_parameter", "arguments": {"name": "gain", "value": 0}}},
                    {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "waterbear_capture_original", "arguments": {"filename_prefix": "gain0_test"}}},
                    {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "waterbear_leave_queue", "arguments": {}}},
                ]
                stdin = io.StringIO("\n".join(json.dumps(r) for r in requests) + "\n")
                stdout = io.StringIO()
                server.serve(stdin=stdin, stdout=stdout)

                responses = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
                self.assertEqual(len(responses), 5)
                for resp in responses:
                    self.assertFalse(resp["result"]["isError"], resp)
                    self.assertNotIn(FAKE_KEY, resp["result"]["content"][0]["text"])

                capture_data = json.loads(responses[3]["result"]["content"][0]["text"])
                self.assertTrue(capture_data["verified"])
                saved_path = Path(capture_data["saved_to"])
                self.assertTrue(saved_path.is_relative_to(out_dir))
                self.assertTrue(saved_path.name.startswith("gain0_test_"))
                self.assertTrue(saved_path.exists())

                # Verify newly saved file via waterbear_verify_jpeg
                verify_resp = server.handle_request(
                    {
                        "jsonrpc": "2.0",
                        "id": 7,
                        "method": "tools/call",
                        "params": {
                            "name": "waterbear_verify_jpeg",
                            "arguments": {
                                "path": str(saved_path),
                                "expected_sha256": capture_data["sha256"],
                            },
                        },
                    }
                )
                self.assertFalse(verify_resp["result"]["isError"], verify_resp)

    def test_capture_refuses_symlinks_traversal_bad_prefix_and_overwrite(self) -> None:
        server = self._build_mock_server()
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            real_dir = tmp / "real"
            real_dir.mkdir()
            link_dir = tmp / "link_dir"
            link_dir.symlink_to(real_dir)

            # Symlink in WATERBEAR_OUTPUT_DIR rejected
            with patch.dict(os.environ, {"WATERBEAR_OUTPUT_DIR": str(link_dir)}):
                with self.assertRaises(WaterbearError):
                    server.handlers.call_tool("waterbear_capture_original", {})

            # '..' in WATERBEAR_OUTPUT_DIR rejected
            with patch.dict(os.environ, {"WATERBEAR_OUTPUT_DIR": f"{tmp}/../escape"}):
                with self.assertRaises(WaterbearError):
                    server.handlers.call_tool("waterbear_capture_original", {})

            # Bad filename_prefix rejected
            with patch.dict(os.environ, {"WATERBEAR_OUTPUT_DIR": str(real_dir)}):
                for bad_prefix in ("../evil", "a/b", "prefix with space", "x" * 41):
                    with self.assertRaises(WaterbearError):
                        server.handlers.call_tool(
                            "waterbear_capture_original",
                            {"filename_prefix": bad_prefix},
                        )

            # Existing file must never be overwritten (O_EXCL)
            existing = real_dir / "fixed.jpg"
            existing.write_bytes(b"original-content")
            with self.assertRaises(FileExistsError):
                write_capture_exclusive(real_dir, "fixed.jpg", b"new-content")
            self.assertEqual(existing.read_bytes(), b"original-content")

    def test_verify_jpeg_enforces_allowlist_and_blocks_traversal_symlink_fifo(self) -> None:
        server = self._build_mock_server()
        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            allowed_dir = tmp / "allowed"
            outside_dir = tmp / "outside"
            allowed_dir.mkdir()
            outside_dir.mkdir()

            outside_jpg = outside_dir / "sample.jpg"
            outside_jpg.write_bytes(SAMPLE_JPEG.read_bytes())

            link_inside = allowed_dir / "symlink.jpg"
            link_inside.symlink_to(outside_jpg)

            fifo_inside = allowed_dir / "fifo.jpg"
            os.mkfifo(fifo_inside)

            with patch.dict(
                os.environ,
                {
                    "WATERBEAR_OUTPUT_DIR": str(allowed_dir),
                    "WATERBEAR_ALLOWED_VERIFY_DIRS": "",
                },
            ):
                # Outside allowlist rejected
                with self.assertRaises(WaterbearError):
                    server.handlers.call_tool(
                        "waterbear_verify_jpeg", {"path": str(outside_jpg)}
                    )
                # Traversal '..' rejected
                with self.assertRaises(WaterbearError):
                    server.handlers.call_tool(
                        "waterbear_verify_jpeg",
                        {"path": f"{allowed_dir}/../outside/sample.jpg"},
                    )
                # Symlink inside allowed dir rejected
                with self.assertRaises(WaterbearError):
                    server.handlers.call_tool(
                        "waterbear_verify_jpeg", {"path": str(link_inside)}
                    )
                # FIFO inside allowed dir rejected
                with self.assertRaises(WaterbearError):
                    server.handlers.call_tool(
                        "waterbear_verify_jpeg", {"path": str(fifo_inside)}
                    )

    def test_full_chain_redaction_and_allowlist_for_fastmcp_wrapper(self) -> None:
        server = self._build_mock_server(extra_secret_field=True, leave_fails=True)
        # Allowlist drops debug_echo and FastMCP wrapper redacts secrets
        sanitized = _call_tool_sanitized(server.handlers, "waterbear_get_status", {})
        self.assertNotIn("debug_echo", sanitized)
        self.assertNotIn("state_note", sanitized)
        self.assertEqual(sanitized["state"], "LEASED")

        with self.assertRaises(WaterbearError) as ctx:
            _call_tool_sanitized(server.handlers, "waterbear_leave_queue", {})
        self.assertNotIn(FAKE_KEY, str(ctx.exception))

    def test_stdio_malformed_inputs_and_recovery(self) -> None:
        server = self._build_mock_server()
        deep_json = "[" * (MAX_JSON_DEPTH + 5) + "1" + "]" * (MAX_JSON_DEPTH + 5)
        oversized_line = json.dumps(
            {"jsonrpc": "2.0", "id": 99, "method": "ping", "pad": "A" * MAX_STDIO_LINE_BYTES}
        )
        lines = [
            oversized_line,
            "[1, 2, 3]",
            json.dumps({"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": [1, 2]}),
            json.dumps({"jsonrpc": "2.0", "id": 11, "method": "tools/call", "params": {"name": "waterbear_get_status", "arguments": ["bad"]}}),
            deep_json,
            json.dumps({"jsonrpc": "2.0", "id": 12, "method": "ping"}),
        ]
        stdin = io.StringIO("\n".join(lines) + "\n")
        stdout = io.StringIO()
        server.serve(stdin=stdin, stdout=stdout)

        responses = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(responses), 6)
        self.assertEqual(responses[0]["error"]["code"], -32600)
        self.assertEqual(responses[1]["error"]["code"], -32600)
        self.assertEqual(responses[2]["error"]["code"], -32602)
        self.assertEqual(responses[3]["error"]["code"], -32602)
        self.assertEqual(responses[4]["error"]["code"], -32700)
        # Server remained alive and answered final ping
        self.assertEqual(responses[5], {"jsonrpc": "2.0", "id": 12, "result": {}})

    def test_join_queue_rejects_non_finite_timeouts(self) -> None:
        server = self._build_mock_server()
        for bad in (True, float("nan"), float("inf"), 0, -1, 181):
            with self.assertRaises(WaterbearError):
                server.handlers.call_tool(
                    "waterbear_join_queue",
                    {"wait": True, "timeout_seconds": bad},
                )

    def test_cli_and_standalone_verify_reject_bad_hash_and_special_files(self) -> None:
        bad_hash = "INVALID_HASH_WITH_SECRET_INPUT"
        stderr_buf = io.StringIO()
        with patch("sys.stderr", stderr_buf):
            rc = main_verify([str(SAMPLE_JPEG), "--expected-sha256", bad_hash])
        self.assertEqual(rc, 1)
        self.assertNotIn(bad_hash, stderr_buf.getvalue())

        stderr_buf2 = io.StringIO()
        with patch("sys.stderr", stderr_buf2):
            rc2 = verify_capture.main([str(SAMPLE_JPEG), "--expected-sha256", bad_hash])
        self.assertEqual(rc2, 1)
        self.assertNotIn(bad_hash, stderr_buf2.getvalue())

        with tempfile.TemporaryDirectory() as tmpdir:
            tmp = Path(tmpdir)
            fifo = tmp / "fifo.jpg"
            os.mkfifo(fifo)
            with patch("sys.stderr", io.StringIO()):
                self.assertEqual(verify_capture.main([str(fifo)]), 1)

            huge = tmp / "huge.jpg"
            with open(huge, "wb") as f:
                f.truncate(MAX_JPEG_BYTES + 1)
            with patch("sys.stderr", io.StringIO()):
                self.assertEqual(verify_capture.main([str(huge)]), 1)

    def test_basic_gain_capture_warns_when_release_fails_after_join_attempt(self) -> None:
        class FailingJoinLeaveClient:
            def status(self):
                return {"state": "READY"}

            def wait_for_active_turn(self, timeout=90.0):
                raise WaterbearError("join timed out after hitting server")

            def leave_queue(self):
                raise WaterbearError(f"leave failed {FAKE_KEY}")

        stderr_buf = io.StringIO()
        with (
            patch.dict(os.environ, {"WATERBEAR_AGENT_KEY": FAKE_KEY}),
            patch("examples.basic_gain_capture.WaterbearClient", return_value=FailingJoinLeaveClient()),
            patch("sys.stderr", stderr_buf),
        ):
            with self.assertRaises(WaterbearError):
                basic_gain_capture.main()
        err_text = stderr_buf.getvalue()
        self.assertIn("租约释放未确认", err_text)
        self.assertNotIn(FAKE_KEY, err_text)


if __name__ == "__main__":
    unittest.main()
