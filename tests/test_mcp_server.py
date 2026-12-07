"""Mocked unit tests for waterbear_mcp.server MCP stdio protocol & tools."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import tempfile
import unittest
from pathlib import Path

from waterbear_mcp.client import WaterbearClient
from waterbear_mcp.server import StdioMCPServer, TOOL_DEFINITIONS, WaterbearToolHandlers

SAMPLE_JPEG = (
    Path(__file__).resolve().parent.parent
    / "examples"
    / "samples"
    / "verified-5mp-sample.jpg"
)
FAKE_KEY = "m0k_test_mock_mcp_0987654321"


class MCPServerTests(unittest.TestCase):
    def _build_mock_server(self) -> StdioMCPServer:
        jpeg_bytes = SAMPLE_JPEG.read_bytes()
        digest = hashlib.sha256(jpeg_bytes).hexdigest()
        b64 = base64.b64encode(jpeg_bytes).decode("ascii")

        def fake_transport(request, timeout):
            path = request.full_url.rsplit("/", 1)[-1]
            payload = None if request.data is None else json.loads(request.data.decode("utf-8"))
            if path == "status":
                return {
                    "state": "LEASED",
                    "controls": {"gain": 100},
                    "control_specs": [{"name": "gain", "min": 0, "max": 100, "step": 1}],
                    "mode": {"width": 2592, "height": 1944, "fps": 15},
                }
            if path == "queue":
                action = payload["action"]
                if action in ("join", "status"):
                    return {"phase": "active"}
                if action == "leave":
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
        for tool in TOOL_DEFINITIONS:
            self.assertEqual(tool["inputSchema"]["type"], "object")

    def test_full_mock_stdio_workflow(self) -> None:
        server = self._build_mock_server()
        with tempfile.TemporaryDirectory() as tmpdir:
            out_file = Path(tmpdir) / "captured.jpg"
            requests = [
                {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "waterbear_get_status", "arguments": {}}},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "waterbear_join_queue", "arguments": {"wait": True}}},
                {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "waterbear_set_parameter", "arguments": {"name": "gain", "value": 0}}},
                {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "waterbear_capture_original", "arguments": {"output_path": str(out_file)}}},
                {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "waterbear_verify_jpeg", "arguments": {"path": str(out_file)}}},
                {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "waterbear_leave_queue", "arguments": {}}},
            ]
            stdin = io.StringIO("\n".join(json.dumps(r) for r in requests) + "\n")
            stdout = io.StringIO()
            server.serve(stdin=stdin, stdout=stdout)

            responses = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
            self.assertEqual(len(responses), 6)
            for resp in responses:
                self.assertFalse(resp["result"]["isError"], resp)
                self.assertNotIn(FAKE_KEY, resp["result"]["content"][0]["text"])

            capture_data = json.loads(responses[3]["result"]["content"][0]["text"])
            self.assertTrue(capture_data["verified"])
            self.assertEqual((capture_data["width"], capture_data["height"]), (2592, 1944))
            self.assertTrue(out_file.exists())

            leave_data = json.loads(responses[5]["result"]["content"][0]["text"])
            self.assertEqual(leave_data["phase"], "idle")


if __name__ == "__main__":
    unittest.main()
