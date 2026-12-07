#!/usr/bin/env python3
"""End-to-end example: status -> join -> tune gain -> 5MP capture & SHA-256 verify -> leave."""

from __future__ import annotations

import os
import sys
from datetime import datetime, timezone
from pathlib import Path

from waterbear_mcp import WaterbearClient, WaterbearError, redact_key
from waterbear_mcp.server import get_controlled_output_dir, write_capture_exclusive


def main() -> int:
    if not os.environ.get("WATERBEAR_AGENT_KEY"):
        raise SystemExit(
            "Set WATERBEAR_AGENT_KEY in your environment before running this example."
        )

    client = WaterbearClient()
    state = client.status()
    if state.get("state") not in {"READY", "LEASED"}:
        raise WaterbearError(f"Camera unavailable (state={state.get('state')!r}).")

    attempted_join = False
    try:
        attempted_join = True
        turn = client.wait_for_active_turn(timeout=90.0)
        if turn.get("phase") != "active":
            raise WaterbearError("No active turn acquired.")

        active_state = client.status()
        if active_state.get("state") != "LEASED":
            raise WaterbearError("Expected state == 'LEASED' during active turn.")

        gain_spec = client.get_control_spec(active_state, "gain")
        current_gain = active_state.get("controls", {}).get("gain")
        if (
            gain_spec
            and type(current_gain) is int
            and type(gain_spec.get("step")) is int
            and type(gain_spec.get("min")) is int
            and type(gain_spec.get("max")) is int
        ):
            step = gain_spec["step"]
            target_gain = max(gain_spec["min"], current_gain - step)
            if target_gain == current_gain:
                target_gain = min(gain_spec["max"], current_gain + step)
            if target_gain != current_gain:
                client.set_parameter("gain", target_gain)
                print(f"Updated gain: {current_gain} -> {target_gain}")

        verified = client.capture(verify=True)
        out_dir: Path = get_controlled_output_dir()
        ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        filename = f"capture_{ts}_{verified.sha256[:12]}.jpg"
        saved_path = write_capture_exclusive(out_dir, filename, verified.jpeg_bytes)
        print(
            f"Saved {saved_path} ({verified.width}x{verified.height}, "
            f"{len(verified.jpeg_bytes)} bytes, sha256={verified.sha256})"
        )
    finally:
        if attempted_join:
            try:
                release = client.leave_queue()
                if release.get("phase") == "idle":
                    print("Released exclusive turn (phase=idle).")
                else:
                    print(
                        "WARNING: 租约释放未确认 (lease release unconfirmed); "
                        "allow the current turn to expire before joining again.",
                        file=sys.stderr,
                    )
            except Exception as exc:
                print(
                    f"WARNING: 租约释放未确认 (lease release unconfirmed): {redact_key(str(exc))}",
                    file=sys.stderr,
                )

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
