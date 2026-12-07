#!/usr/bin/env python3
"""End-to-end example: status -> join -> tune gain -> 5MP capture & SHA-256 verify -> leave."""

from __future__ import annotations

import os
from pathlib import Path

from waterbear_mcp import WaterbearClient, WaterbearError


def main() -> int:
    if not os.environ.get("WATERBEAR_AGENT_KEY"):
        raise SystemExit(
            "Set WATERBEAR_AGENT_KEY in your environment before running this example."
        )

    client = WaterbearClient()
    state = client.status()
    if state.get("state") not in {"READY", "LEASED"}:
        raise WaterbearError(f"Camera unavailable (state={state.get('state')!r}).")

    joined = False
    try:
        turn = client.wait_for_active_turn(timeout=90.0)
        joined = turn.get("phase") == "active"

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
        out_path = Path("waterbear-original.jpg")
        out_path.write_bytes(verified.jpeg_bytes)
        print(
            f"Saved {out_path} ({verified.width}x{verified.height}, "
            f"{len(verified.jpeg_bytes)} bytes, sha256={verified.sha256})"
        )
    finally:
        if joined:
            client.leave_queue()
            print("Released exclusive turn (phase=idle).")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
