#!/usr/bin/env python3
"""Zero-dependency (stdlib-only) integrity verifier for Waterbear 5MP JPEG captures.

Verification boundaries:
1. Without Pillow, this script validates JPEG SOI/SOF frame markers and 2592x1944
   dimensions (full pixel decoding requires Pillow's Image.verify()).
2. Local SHA-256 matching proves byte integrity against a reference digest or
   /api/control/capture response.
3. Physical optical acquisition is attested by Waterbear Microscope's live
   server-side capture workflow, not by offline hashing alone.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import stat
import struct
import sys
from pathlib import Path

EXPECTED_SIZE = (2592, 1944)
MAX_JPEG_BYTES = 16 * 1024 * 1024
SHA256_HEX_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")
SOF_MARKERS = frozenset(
    {
        0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
        0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF,
    }
)


def read_regular_jpeg_bounded(file_path: Path, *, max_bytes: int = MAX_JPEG_BYTES) -> bytes:
    """Safely read a regular non-symlink file with strict upper byte bounds."""
    st_l = os.lstat(file_path)
    if stat.S_ISLNK(st_l.st_mode):
        raise ValueError("Refusing to read symbolic link.")
    if not stat.S_ISREG(st_l.st_mode):
        raise ValueError("Refusing to read non-regular file (directory, FIFO, device, or socket).")
    if st_l.st_size > max_bytes:
        raise ValueError(f"File exceeds maximum allowed size ({max_bytes} bytes).")

    open_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    fd = os.open(file_path, open_flags)
    try:
        st_f = os.fstat(fd)
        if not stat.S_ISREG(st_f.st_mode):
            raise ValueError("Refusing to read non-regular file.")
        if (st_l.st_dev, st_l.st_ino) != (st_f.st_dev, st_f.st_ino):
            raise ValueError("File changed during open; aborting read.")
        if st_f.st_size > max_bytes:
            raise ValueError(f"File exceeds maximum allowed size ({max_bytes} bytes).")
        with os.fdopen(fd, "rb") as handle:
            fd = -1
            data = handle.read(max_bytes + 1)
    finally:
        if fd >= 0:
            os.close(fd)

    if len(data) > max_bytes:
        raise ValueError(f"File exceeds maximum allowed size ({max_bytes} bytes).")
    return data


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

    expected_sha256: str | None = None
    if args.expected_sha256 is not None:
        if not SHA256_HEX_PATTERN.fullmatch(args.expected_sha256):
            print(
                "VERIFICATION FAILED: Invalid --expected-sha256; "
                "must be a 64-character hexadecimal string.",
                file=sys.stderr,
            )
            return 1
        expected_sha256 = args.expected_sha256.lower()

    file_path = Path(args.path)
    try:
        data = read_regular_jpeg_bounded(file_path, max_bytes=MAX_JPEG_BYTES)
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
    if expected_sha256 is not None and digest != expected_sha256:
        print(
            f"VERIFICATION FAILED: SHA-256 mismatch "
            f"(expected {expected_sha256}, got {digest})",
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
