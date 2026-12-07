"""Command-line entrypoints for waterbear-mcp and waterbear-verify."""

from __future__ import annotations

import argparse
import json
import sys

from .client import WaterbearError, redact_key, validate_sha256_hex, verify_jpeg_file
from .server import run_mcp_server


def main_mcp() -> int:
    """Start the Waterbear Microscope MCP stdio server."""
    try:
        run_mcp_server()
    except Exception as exc:
        print(f"MCP SERVER FAILED: {redact_key(str(exc))}", file=sys.stderr)
        return 1
    return 0


def main_verify(argv: list[str] | None = None) -> int:
    """Verify a captured 5MP JPEG file's resolution and SHA-256 digest."""
    parser = argparse.ArgumentParser(
        prog="waterbear-verify",
        description="Verify a Waterbear Microscope 2592x1944 JPEG and its SHA-256 digest.",
    )
    parser.add_argument("path", help="Path to the JPEG file to verify.")
    parser.add_argument(
        "--expected-sha256",
        default=None,
        help="Optional 64-char hex SHA-256 digest to compare against.",
    )
    args = parser.parse_args(argv)
    try:
        expected = (
            validate_sha256_hex(args.expected_sha256)
            if args.expected_sha256 is not None
            else None
        )
        digest, width, height, nbytes = verify_jpeg_file(
            args.path, expected_sha256=expected
        )
    except Exception as exc:
        print(f"VERIFICATION FAILED: {redact_key(str(exc))}", file=sys.stderr)
        return 1

    print(
        json.dumps(
            {
                "verified": True,
                "format": "JPEG",
                "width": width,
                "height": height,
                "bytes": nbytes,
                "sha256": digest,
            },
            indent=2,
        )
    )
    return 0
