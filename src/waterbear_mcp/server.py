"""Standard MCP stdio server for Waterbear Microscope public control API."""

from __future__ import annotations

import json
import os
import re
import stat
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, TextIO

from .client import (
    WaterbearClient,
    WaterbearError,
    redact_key,
    validate_sha256_hex,
    validate_timeout_seconds,
    verify_jpeg_file,
)

SERVER_NAME = "waterbear-microscope"
SERVER_VERSION = "0.1.1"
PROTOCOL_VERSION = "2024-11-05"

MAX_STDIO_LINE_BYTES = 1 * 1024 * 1024
MAX_JSON_DEPTH = 32
FILENAME_PREFIX_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,40}$")
DEFAULT_OUTPUT_DIRNAME = "waterbear_captures"
REPO_SAMPLES_DIR = Path(__file__).resolve().parent.parent.parent / "examples" / "samples"

TOOL_RESULT_ALLOWLISTS: dict[str, frozenset[str]] = {
    "waterbear_get_status": frozenset(
        {"state", "controls", "control_specs", "mode", "modes", "first_sharp_frame_ts"}
    ),
    "waterbear_join_queue": frozenset(
        {"phase", "position", "expires_at", "remaining_seconds", "turn_seconds"}
    ),
    "waterbear_queue_status": frozenset(
        {"phase", "position", "expires_at", "remaining_seconds", "turn_seconds"}
    ),
    "waterbear_leave_queue": frozenset({"phase", "restored", "released"}),
    "waterbear_set_parameter": frozenset({"controls", "name", "value", "state"}),
    "waterbear_capture_original": frozenset(
        {"verified", "format", "width", "height", "bytes", "sha256", "saved_to"}
    ),
    "waterbear_verify_jpeg": frozenset(
        {"verified", "path", "format", "width", "height", "bytes", "sha256"}
    ),
}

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
                    "description": "Max seconds to wait for an active turn (1 to 180, default: 90).",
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
            "verify Base64 + SHA-256 + dimensions, and write it exclusively into the "
            "server-controlled output directory (WATERBEAR_OUTPUT_DIR or ./waterbear_captures)."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "filename_prefix": {
                    "type": "string",
                    "description": (
                        "Optional filename prefix matching ^[A-Za-z0-9_-]{1,40}$ "
                        "(default: 'capture')."
                    ),
                    "pattern": "^[A-Za-z0-9_-]{1,40}$",
                },
            },
            "additionalProperties": False,
        },
    },
    {
        "name": "waterbear_verify_jpeg",
        "description": (
            "Offline verification of a local JPEG file inside allowed directories "
            "(WATERBEAR_OUTPUT_DIR, examples/samples, or WATERBEAR_ALLOWED_VERIFY_DIRS): "
            "checks JPEG format, 2592x1944 resolution, and SHA-256 digest."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "path": {
                    "type": "string",
                    "description": "Path to the JPEG file inside an allowed verification directory.",
                },
                "expected_sha256": {
                    "type": "string",
                    "description": "Optional 64-char hex SHA-256 digest to compare against.",
                    "pattern": "^[0-9a-fA-F]{64}$",
                },
            },
            "required": ["path"],
            "additionalProperties": False,
        },
    },
]


def _sanitize_value(value: Any) -> Any:
    """Recursively redact any Waterbear key patterns from structured tool results."""
    if isinstance(value, str):
        return redact_key(value)
    if isinstance(value, list):
        return [_sanitize_value(item) for item in value]
    if isinstance(value, tuple):
        return [_sanitize_value(item) for item in value]
    if isinstance(value, dict):
        return {
            (redact_key(k) if isinstance(k, str) else k): _sanitize_value(v)
            for k, v in value.items()
        }
    return value


def sanitize_tool_output(tool_name: str, payload: dict[str, Any]) -> dict[str, Any]:
    """Apply per-tool field allowlist and recursive key redaction."""
    if not isinstance(payload, dict):
        raise WaterbearError("Tool returned an unexpected non-object result.")
    allowlist = TOOL_RESULT_ALLOWLISTS.get(tool_name)
    if allowlist is not None:
        filtered = {k: v for k, v in payload.items() if k in allowlist}
    else:
        filtered = dict(payload)
    sanitized = _sanitize_value(filtered)
    assert isinstance(sanitized, dict)
    return sanitized


def _assert_no_symlinks_on_path(raw_path: str | Path, *, expect_dir: bool) -> Path:
    """Validate no '..' segments and no symlinks anywhere along the path hierarchy."""
    raw_str = str(raw_path)
    if not raw_str.strip() or "\x00" in raw_str:
        raise WaterbearError("Invalid path.")
    raw_obj = Path(raw_str)
    if any(part == ".." for part in raw_obj.parts):
        raise WaterbearError("Path traversal ('..') is forbidden.")

    normalized = Path(os.path.abspath(raw_obj))
    parts = normalized.parts
    if not parts:
        raise WaterbearError("Invalid path.")

    current = Path(parts[0])
    try:
        st_root = os.lstat(current)
        if stat.S_ISLNK(st_root.st_mode):
            raise WaterbearError("Refusing path containing symbolic link.")
    except OSError as exc:
        raise WaterbearError(f"Cannot inspect root path: {exc}") from None

    for idx, part in enumerate(parts[1:], start=1):
        current = current / part
        is_last = idx == len(parts) - 1
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise WaterbearError(f"Cannot inspect path component: {exc}") from None

        if stat.S_ISLNK(st.st_mode):
            raise WaterbearError("Refusing path containing symbolic link.")
        if (not is_last or expect_dir) and not stat.S_ISDIR(st.st_mode):
            raise WaterbearError("Expected directory component in path.")

    return normalized


def _ensure_safe_directory(dir_path: Path) -> Path:
    """Ensure dir_path exists as a real non-symlink directory without symlinks on its ancestors."""
    normalized = _assert_no_symlinks_on_path(dir_path, expect_dir=True)
    parts = normalized.parts
    current = Path(parts[0])
    for part in parts[1:]:
        current = current / part
        try:
            st = os.lstat(current)
        except FileNotFoundError:
            os.mkdir(current, 0o700)
            st = os.lstat(current)
        if stat.S_ISLNK(st.st_mode) or not stat.S_ISDIR(st.st_mode):
            raise WaterbearError("Output directory path is not a real directory.")
    return normalized


def get_controlled_output_dir() -> Path:
    """Resolve the server-controlled capture output directory."""
    env_dir = os.environ.get("WATERBEAR_OUTPUT_DIR", "").strip()
    target = Path(env_dir) if env_dir else (Path.cwd() / DEFAULT_OUTPUT_DIRNAME)
    return _assert_no_symlinks_on_path(target, expect_dir=True)


def write_capture_exclusive(out_dir: Path, filename: str, data: bytes) -> Path:
    """Write capture bytes exclusively without following symlinks or overwriting existing files."""
    if "/" in filename or "\\" in filename or ".." in filename or "\x00" in filename:
        raise WaterbearError("Invalid capture filename.")
    safe_dir = _ensure_safe_directory(out_dir)
    target = safe_dir / filename
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    fd = os.open(target, flags, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            fd = -1
            handle.write(data)
    finally:
        if fd >= 0:
            os.close(fd)
    return target


def get_allowed_verify_dirs() -> list[Path]:
    """Return allowed base directories for waterbear_verify_jpeg."""
    candidates: list[Path] = [get_controlled_output_dir()]
    cwd_samples = Path.cwd() / "examples" / "samples"
    for sample_dir in (cwd_samples, REPO_SAMPLES_DIR):
        try:
            normalized = _assert_no_symlinks_on_path(sample_dir, expect_dir=True)
        except WaterbearError:
            continue
        if normalized not in candidates:
            candidates.append(normalized)

    extra = os.environ.get("WATERBEAR_ALLOWED_VERIFY_DIRS", "")
    for entry in extra.split(os.pathsep):
        cleaned = entry.strip()
        if not cleaned:
            continue
        normalized = _assert_no_symlinks_on_path(cleaned, expect_dir=True)
        if normalized not in candidates:
            candidates.append(normalized)
    return candidates


def resolve_allowed_verify_path(raw_path: str) -> Path:
    """Validate that raw_path has no traversal/symlinks and sits inside an allowed directory."""
    candidate = _assert_no_symlinks_on_path(raw_path, expect_dir=False)
    allowed_dirs = get_allowed_verify_dirs()
    if not any(candidate.is_relative_to(allowed_dir) for allowed_dir in allowed_dirs):
        raise WaterbearError(
            "Access denied: path is outside allowed verification directories."
        )
    return candidate


def _check_json_depth(value: Any, *, max_depth: int = MAX_JSON_DEPTH) -> None:
    """Iterative depth check to guard against deeply nested JSON payloads."""
    stack: list[tuple[Any, int]] = [(value, 1)]
    while stack:
        item, depth = stack.pop()
        if depth > max_depth:
            raise ValueError(f"JSON nesting depth exceeds limit ({max_depth}).")
        if isinstance(item, dict):
            for child in item.values():
                if isinstance(child, (dict, list)):
                    stack.append((child, depth + 1))
        elif isinstance(item, list):
            for child in item:
                if isinstance(child, (dict, list)):
                    stack.append((child, depth + 1))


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
        if arguments is not None and not isinstance(arguments, dict):
            raise WaterbearError("Tool arguments must be an object.")
        args = arguments or {}

        if name == "waterbear_get_status":
            result = self._client().status()
            return sanitize_tool_output(name, result)

        if name == "waterbear_join_queue":
            raw_wait = args.get("wait", True)
            if not isinstance(raw_wait, bool):
                raise WaterbearError("'wait' must be a boolean.")
            timeout_seconds = validate_timeout_seconds(
                args.get("timeout_seconds", 90.0),
                name="timeout_seconds",
                minimum=1.0,
                maximum=180.0,
            )
            client = self._client()
            if raw_wait:
                result = client.wait_for_active_turn(timeout=timeout_seconds)
            else:
                result = client.join_queue()
            return sanitize_tool_output(name, result)

        if name == "waterbear_queue_status":
            result = self._client().queue_status()
            return sanitize_tool_output(name, result)

        if name == "waterbear_leave_queue":
            result = self._client().leave_queue()
            return sanitize_tool_output(name, result)

        if name == "waterbear_set_parameter":
            param_name = args.get("name")
            param_value = args.get("value")
            if not isinstance(param_name, str) or not param_name:
                raise WaterbearError("'name' must be a non-empty string.")
            if type(param_value) is not int:
                raise WaterbearError("'value' must be an integer.")
            result = self._client().set_parameter(param_name, param_value)
            return sanitize_tool_output(name, result)

        if name == "waterbear_capture_original":
            prefix = args.get("filename_prefix", "capture")
            if prefix is None:
                prefix = "capture"
            if not isinstance(prefix, str) or not FILENAME_PREFIX_PATTERN.fullmatch(prefix):
                raise WaterbearError(
                    "'filename_prefix' must match ^[A-Za-z0-9_-]{1,40}$."
                )
            verified = self._client().capture(verify=True)
            out_dir = get_controlled_output_dir()
            timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
            filename = f"{prefix}_{timestamp}_{verified.sha256[:12]}.jpg"
            saved_path = write_capture_exclusive(out_dir, filename, verified.jpeg_bytes)
            return sanitize_tool_output(
                name,
                {
                    "verified": True,
                    "format": "JPEG",
                    "width": verified.width,
                    "height": verified.height,
                    "bytes": len(verified.jpeg_bytes),
                    "sha256": verified.sha256,
                    "saved_to": str(saved_path),
                },
            )

        if name == "waterbear_verify_jpeg":
            path = args.get("path")
            expected = args.get("expected_sha256")
            if not isinstance(path, str) or not path.strip():
                raise WaterbearError("'path' must be a non-empty string.")
            if expected is not None:
                expected = validate_sha256_hex(expected)
            safe_path = resolve_allowed_verify_path(path)
            digest, width, height, nbytes = verify_jpeg_file(
                safe_path, expected_sha256=expected
            )
            return sanitize_tool_output(
                name,
                {
                    "verified": True,
                    "path": str(safe_path),
                    "format": "JPEG",
                    "width": width,
                    "height": height,
                    "bytes": nbytes,
                    "sha256": digest,
                },
            )

        raise WaterbearError(f"Unknown tool: {name}")


class StdioMCPServer:
    """Zero-dependency JSON-RPC 2.0 MCP stdio server (also used for unit tests)."""

    def __init__(self, handlers: WaterbearToolHandlers | None = None) -> None:
        self.handlers = handlers or WaterbearToolHandlers()

    @staticmethod
    def _error_response(req_id: Any, code: int, message: str) -> dict[str, Any]:
        safe_id = req_id if isinstance(req_id, (str, int)) else None
        return {
            "jsonrpc": "2.0",
            "id": safe_id,
            "error": {"code": code, "message": redact_key(message)},
        }

    def handle_request(self, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, dict):
            return self._error_response(
                None, -32600, "Invalid Request: JSON body must be an object."
            )

        req_id = message.get("id")
        method = message.get("method")
        if not isinstance(method, str) or not method:
            return self._error_response(
                req_id, -32600, "Invalid Request: 'method' must be a non-empty string."
            )

        if "params" in message and message["params"] is not None:
            if not isinstance(message["params"], dict):
                if req_id is None:
                    return None
                return self._error_response(
                    req_id, -32602, "Invalid params: expected a JSON object."
                )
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
            tool_name = params.get("name")
            arguments = params.get("arguments")
            if not isinstance(tool_name, str) or not tool_name:
                return self._error_response(
                    req_id, -32602, "Invalid params: 'name' must be a non-empty string."
                )
            if arguments is not None and not isinstance(arguments, dict):
                return self._error_response(
                    req_id, -32602, "Invalid params: 'arguments' must be an object."
                )
            try:
                payload = self.handlers.call_tool(tool_name, arguments or {})
                return {
                    "jsonrpc": "2.0",
                    "id": req_id,
                    "result": {
                        "content": [
                            {
                                "type": "text",
                                "text": redact_key(
                                    json.dumps(payload, ensure_ascii=False, indent=2)
                                ),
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

        return self._error_response(req_id, -32601, f"Method not found: {method}")

    def serve(self, stdin: TextIO | None = None, stdout: TextIO | None = None) -> None:
        in_stream = stdin or sys.stdin
        out_stream = stdout or sys.stdout
        while True:
            raw_line = in_stream.readline(MAX_STDIO_LINE_BYTES + 1)
            if not raw_line:
                break
            oversized = len(raw_line.encode("utf-8", errors="replace")) > MAX_STDIO_LINE_BYTES
            if oversized:
                if not raw_line.endswith("\n"):
                    while True:
                        chunk = in_stream.readline(MAX_STDIO_LINE_BYTES)
                        if not chunk or chunk.endswith("\n"):
                            break
                err = self._error_response(
                    None,
                    -32600,
                    f"Request line exceeds maximum size ({MAX_STDIO_LINE_BYTES} bytes).",
                )
                out_stream.write(json.dumps(err) + "\n")
                out_stream.flush()
                continue

            line = raw_line.strip()
            if not line:
                continue

            try:
                message = json.loads(line)
                _check_json_depth(message, max_depth=MAX_JSON_DEPTH)
            except (json.JSONDecodeError, RecursionError, ValueError) as exc:
                err = self._error_response(None, -32700, f"Parse error: {exc}")
                out_stream.write(json.dumps(err) + "\n")
                out_stream.flush()
                continue

            try:
                reply = self.handle_request(message)
            except Exception as exc:
                req_id = message.get("id") if isinstance(message, dict) else None
                reply = self._error_response(req_id, -32603, f"Internal error: {exc}")

            if reply is not None:
                out_stream.write(json.dumps(reply, ensure_ascii=False) + "\n")
                out_stream.flush()


def _call_tool_sanitized(
    handlers: WaterbearToolHandlers,
    name: str,
    arguments: dict[str, Any],
) -> dict[str, Any]:
    """Shared wrapper for FastMCP tools ensuring sanitized output and redacted errors."""
    try:
        result = handlers.call_tool(name, arguments)
        return sanitize_tool_output(name, result)
    except WaterbearError as exc:
        raise WaterbearError(redact_key(str(exc))) from None
    except Exception as exc:
        raise WaterbearError(redact_key(f"{name} failed: {exc}")) from None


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
        return _call_tool_sanitized(active_handlers, "waterbear_get_status", {})

    @mcp.tool()
    def waterbear_join_queue(wait: bool = True, timeout_seconds: float = 90.0) -> dict[str, Any]:
        """Request an exclusive ~60s optical control turn via /queue (action='join')."""
        return _call_tool_sanitized(
            active_handlers,
            "waterbear_join_queue",
            {"wait": wait, "timeout_seconds": timeout_seconds},
        )

    @mcp.tool()
    def waterbear_queue_status() -> dict[str, Any]:
        """Poll current queue turn phase ('queued', 'active', or 'idle')."""
        return _call_tool_sanitized(active_handlers, "waterbear_queue_status", {})

    @mcp.tool()
    def waterbear_leave_queue() -> dict[str, Any]:
        """Release the active exclusive control turn (/queue action='leave')."""
        return _call_tool_sanitized(active_handlers, "waterbear_leave_queue", {})

    @mcp.tool()
    def waterbear_set_parameter(name: str, value: int) -> dict[str, Any]:
        """Update an optical parameter within control_specs bounds during an active turn."""
        return _call_tool_sanitized(
            active_handlers,
            "waterbear_set_parameter",
            {"name": name, "value": value},
        )

    @mcp.tool()
    def waterbear_capture_original(filename_prefix: str | None = None) -> dict[str, Any]:
        """Capture and verify a 5MP (2592x1944) original JPEG into the controlled output dir."""
        args: dict[str, Any] = {}
        if filename_prefix is not None:
            args["filename_prefix"] = filename_prefix
        return _call_tool_sanitized(active_handlers, "waterbear_capture_original", args)

    @mcp.tool()
    def waterbear_verify_jpeg(path: str, expected_sha256: str | None = None) -> dict[str, Any]:
        """Offline verification of a local JPEG inside allowed dirs."""
        args: dict[str, Any] = {"path": path}
        if expected_sha256 is not None:
            args["expected_sha256"] = expected_sha256
        return _call_tool_sanitized(active_handlers, "waterbear_verify_jpeg", args)

    mcp.run(transport="stdio")


if __name__ == "__main__":
    run_mcp_server()
