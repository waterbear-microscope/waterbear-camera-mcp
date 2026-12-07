#!/usr/bin/env python3
"""Zero-dependency (stdlib-only) verifier for Waterbear 5MP JPEG captures."""

from __future__ import annotations

import argparse
import hashlib
import json
import struct
import sys
from pathlib import Path

EXPECTED_SIZE = (2592, 1944)
SOF_MARKERS = frozenset(
    {
        0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
        0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
    }
)


def read_jpeg_dimensions(data: bytes) -> tuple[int, int]:
    """Parse JPEG SOF marker using only the Python standard library."""
    if len(data) < 4 or data[:2] != b"\xff\xd8":
        raise ValueError("Not a valid JPEG file (missing SOI marker).")
    idx = 2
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
        if marker in SOF_MARKERS and seg_len >= 7:
            height, width = struct.unpack(">HH", data[idx + 3 : idx + 7])
            return width, height
        idx += seg_len
    raise ValueError("Could not locate JPEG SOF frame header.")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Verify a Waterbear Microscope 2592x1944 JPEG and its SHA-256 digest."
    )
    parser.add_argument("path", help="Path to JPEG file.")
    parser.add_argument(
        "--expected-sha256",
        default=None,
        help="Optional expected 64-char hex SHA-256 digest.",
    )
    args = parser.parse_args(argv)

    file_path = Path(args.path)
    try:
        data = file_path.read_bytes()
        width, height = read_jpeg_dimensions(data)
    except (OSError, ValueError) as exc:
        print(f"VERIFICATION FAILED: {exc}", file=sys.stderr)
        return 1

    if (width, height) != EXPECTED_SIZE:
        print(
            f"VERIFICATION FAILED: expected {EXPECTED_SIZE[0]}x{EXPECTED_SIZE[1]}, "
            f"got {width}x{height}",
            file=sys.stderr,
        )
        return 1

    digest = hashlib.sha256(data).hexdigest()
    if args.expected_sha256 is not None:
        expected = args.expected_sha256.strip().lower()
        if digest != expected:
            print(
                f"VERIFICATION FAILED: SHA-256 mismatch "
                f"(expected {expected}, got {digest})",
                file=sys.stderr,
            )
            return 1

    print(
        json.dumps(
            {
                "verified": True,
                "format": "JPEG",
                "width": width,
                "height": height,
                "bytes": len(data),
                "sha256": digest,
            },
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
