"""Standard MCP stdio server for Waterbear Microscope public control API."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Callable, TextIO

from .client import (
    WaterbearClient,
    WaterbearError,
    redact_key,
    verify_jpeg_file,
)

SERVER_NAME = "waterbear-microscope"
SERVER_VERSION = "0.1.0"
PROTOCOL_VERSION = "2024-11-05"

TOOL_DEFINITIONS: list[dict[str, Any]] = [
    {
        "name": "waterbear_get_status",
        "description": (
            "Get current Waterbear Microscope status, optical controls "
            "(gain, exposure_time_absolute), control_specs bounds, and active mode."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "waterbear_join_queue",
        "description": (
            "Request an exclusive ~60s optical control turn via /queue (action='join'). "
            "Optionally wait until phase becomes 'active'."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "wait": {
                    "type": "boolean",
                    "description": "Whether to poll until the turn is active (default: true).",
                    "default": True,
                },
                "timeout_seconds": {
                    "type": "number",
                    "description": "Max seconds to wait for an active turn (default: 90).",
                    "default": 90.0,
                    "minimum": 1.0,
                    "maximum": 180.0,
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "waterbear_queue_status",
        "description": "Poll current queue turn phase ('queued', 'active', or 'idle').",
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "waterbear_leave_queue",
        "description": (
            "Release the active exclusive control turn (/queue action='leave'), "
            "restoring camera defaults. Automatically retries once on transient 502/503/504."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "waterbear_set_parameter",
        "description": (
            "Update an optical parameter (such as 'gain' or 'exposure_time_absolute') "
            "within control_specs bounds during an active turn."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "name": {
                    "type": "string",
                    "description": "Control name from status.control_specs (e.g. 'gain').",
                },
                "value": {
                    "type": "integer",
                    "description": "Target integer value aligned with min/max/step.",
                },
            },
            "required": ["name", "value"],
            "additionalProperties": False,
        },
    },
    {
        "name": "waterbear_capture_original",
        "description": (
            "Capture a 5MP (2592x1944) original JPEG during an active turn, strictly "
            "verify Base64 + SHA-256 + dimensions, and optionally write it to output_path."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "output_path": {
                    "type": "string",
                    "description": "Optional file path to save the verified JPEG.",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "waterbear_verify_jpeg",
        "description": (
            "Offline verification of a local JPEG file: checks JPEG format, "
            "2592x1944 resolution, and SHA-256 digest."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to the JPEG file to verify.",
                },
                "expected_sha256": {
                    "type": "string",
                    "description": "Optional 64-char hex SHA-256 digest to compare against.",
                },
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
]


class WaterbearToolHandlers:
    """Testable tool dispatcher backing the MCP stdio server."""

    def __init__(
        self,
        client_factory: Callable[[], WaterbearClient] | None = None,
    ) -> None:
        self._client_factory = client_factory or WaterbearClient

    def _client(self) -> WaterbearClient:
        return self._client_factory()

    def call_tool(self, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
        args = arguments or {}
        if name == "waterbear_get_status":
            return self._client().status()

        if name == "waterbear_join_queue":
            wait = bool(args.get("wait", True))
            timeout_seconds = float(args.get("timeout_seconds", 90.0))
            client = self._client()
            if wait:
                return client.wait_for_active_turn(timeout=timeout_seconds)
            return client.join_queue()

        if name == "waterbear_queue_status":
            return self._client().queue_status()

        if name == "waterbear_leave_queue":
            return self._client().leave_queue()

        if name == "waterbear_set_parameter":
            param_name = args.get("name")
            param_value = args.get("value")
            if not isinstance(param_name, str) or not param_name:
                raise WaterbearError("'name' must be a non-empty string.")
            if type(param_value) is not int:
                raise WaterbearError("'value' must be an integer.")
            return self._client().set_parameter(param_name, param_value)

        if name == "waterbear_capture_original":
            verified = self._client().capture(verify=True)
            saved_to: str | None = None
            output_path = args.get("output_path")
            if output_path is not None:
                if not isinstance(output_path, str) or not output_path.strip():
                    raise WaterbearError("'output_path' must be a non-empty path string.")
                target = Path(output_path)
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(verified.jpeg_bytes)
                saved_to = str(target)
            return {
                "verified": True,
                "format": "JPEG",
                "width": verified.width,
                "height": verified.height,
                "bytes": len(verified.jpeg_bytes),
                "sha256": verified.sha256,
                "saved_to": saved_to,
            }

        if name == "waterbear_verify_jpeg":
            path = args.get("path")
            expected = args.get("expected_sha256")
            if not isinstance(path, str) or not path.strip():
                raise WaterbearError("'path' must be a non-empty string.")
            if expected is not None and not isinstance(expected, str):
                raise WaterbearError("'expected_sha256' must be a string.")
            digest, width, height, nbytes = verify_jpeg_file(
                path, expected_sha256=expected
            )
            return {
                "verified": True,
                "path": path,
                "format": "JPEG",
                "width": width,
                "height": height,
                "bytes": nbytes,
                "sha256": digest,
            }

        raise WaterbearError(f"Unknown tool: {name}")


class StdioMCPServer:
    """Zero-dependency JSON-RPC 2.0 MCP stdio server (also used for unit tests)."""

    def __init__(self, handlers: WaterbearToolHandlers | None = None) -> None:
        self.handlers = handlers or WaterbearToolHandlers()

    def handle_request(self, message: dict[str, Any]) -> dict[str, Any] | None:
        req_id = message.get("id")
        method = message.get("method")
        params = message.get("params") or {}

        if method == "notifications/initialized" or req_id is None:
            return None

        if method == "initialize":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {
                        "name": SERVER_NAME,
                        "version": SERVER_VERSION,
                    },
                },
            }

        if method == "ping":
            return {"jsonrpc": "2.0", "id": req_id, "result": {}}

        if method == "tools/list":
            return {
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {"tools": TOOL_DEFINITIONS},
            }

        if method == "tools/call":
            tool_name = params.get("name", "")
            arguments = params.get("arguments") or {}
            try:
                payload = self.handlers.call_tool(tool_name, arguments)
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": redact_key(json.dumps(payload, ensure_ascii=False, indent=2)),
                            }
                        ],
                        "isError": False,
                    },
                }
            except Exception as exc:
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [{"type": "text", "text": redact_key(str(exc))}],
                        "isError": True,
                    },
                }

        return {
            "jsonrpc": "2.0",
            "id": req_id,
            "error": {"code": -32601, "message": f"Method not found: {method}"},
        }

    def serve(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        in_stream = stdin or sys.stdin
        out_stream = stdout or sys.stdout
        for raw_line in in_stream:
            line = raw_line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except json.JSONDecodeError as exc:
                err = {
                    "jsonrpc": "2.0",
                    "id": None,
                    "error": {"code": -32700, "message": f"Parse error: {exc}"},
                }
                out_stream.write(json.dumps(err) + "\n")
                out_stream.flush()
                continue
            reply = self.handle_request(message)
            if reply is not None:
                out_stream.write(json.dumps(reply, ensure_ascii=False) + "\n")
                out_stream.flush()


def run_mcp_server(handlers: WaterbearToolHandlers | None = None) -> None:
    """Run via official `mcp` SDK if installed, else fallback to StdioMCPServer."""
    active_handlers = handlers or WaterbearToolHandlers()
    try:
        from mcp.server.fastmcp import FastMCP
    except ImportError:
        StdioMCPServer(active_handlers).serve()
        return

    mcp = FastMCP(SERVER_NAME)

    @mcp.tool()
    def waterbear_get_status() -> dict[str, Any]:
        """Get current Waterbear Microscope status, controls, control_specs, and mode."""
        return active_handlers.call_tool("waterbear_get_status", {})

    @mcp.tool()
    def waterbear_join_queue(wait: bool = True, timeout_seconds: float = 90.0) -> dict[str, Any]:
        """Request an exclusive ~60s optical control turn via /queue (action='join')."""
        return active_handlers.call_tool(
            "waterbear_join_queue",
            {"wait": wait, "timeout_seconds": timeout_seconds},
        )

    @mcp.tool()
    def waterbear_queue_status() -> dict[str, Any]:
        """Poll current queue turn phase ('queued', 'active', or 'idle')."""
        return active_handlers.call_tool("waterbear_queue_status", {})

    @mcp.tool()
    def waterbear_leave_queue() -> dict[str, Any]:
        """Release the active exclusive control turn (/queue action='leave')."""
        return active_handlers.call_tool("waterbear_leave_queue", {})

    @mcp.tool()
    def waterbear_set_parameter(name: str, value: int) -> dict[str, Any]:
        """Update an optical parameter within control_specs bounds during an active turn."""
        return active_handlers.call_tool(
            "waterbear_set_parameter", {"name": name, "value": value}
        )

    @mcp.tool()
    def waterbear_capture_original(output_path: str | None = None) -> dict[str, Any]:
        """Capture and verify a 5MP (2592x1944) original JPEG during an active turn."""
        args: dict[str, Any] = {}
        if output_path is not None:
            args["output_path"] = output_path
        return active_handlers.call_tool("waterbear_capture_original", args)

    @mcp.tool()
    def waterbear_verify_jpeg(path: str, expected_sha256: str | None = None) -> dict[str, Any]:
        """Offline verification of a local JPEG file's format, 2592x1944 size, and SHA-256."""
        args: dict[str, Any] = {"path": path}
        if expected_sha256 is not None:
            args["expected_sha256"] = expected_sha256
        return active_handlers.call_tool("waterbear_verify_jpeg", args)

    mcp.run(transport="stdio")


if __name__ == "__main__":
    run_mcp_server()
