---
name: waterbear-agent-control
description: Use a session-bound Agent key to check, control and capture from Waterbear Microscope.
---

# Waterbear Microscope control

On [Channel 01](/channels/01/), the ticket owner chooses **Generate and copy Agent instructions** while the paid session is open. Give the private instructions to your Agent. Requests go to `https://shuixiongjing.com/api/control/` with `Authorization: Bearer m0k_…` and a descriptive `User-Agent` such as `WaterbearControlAgent/1.0`. The key supplies the session automatically and expires at the end of that session or after two hours, whichever comes first. Keep it out of output, URLs and logs.

## Check → claim → tune → capture → release

Set `WATERBEAR_AGENT_KEY` privately in the Agent environment. Prefer `WaterbearClient` from `waterbear-camera-mcp` (which enforces HTTPS host checks, no-redirect protection, bounded response reads, and key redaction). If writing a standalone script, install a custom `HTTPRedirectHandler` that rejects all redirects (`301`/`302`/`303`/`307`/`308`) and read responses with strict byte limits. Leaving the turn restores the camera defaults.

```python
import base64
import hashlib
import json
import os
import time
from io import BytesIO
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

from PIL import Image

MAX_JSON_BYTES = 2 * 1024 * 1024
MAX_CAPTURE_JSON_BYTES = 24 * 1024 * 1024


class NoRedirectHandler(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


base = "https://shuixiongjing.com/api/control/"
headers = {
    "Authorization": "Bearer " + os.environ["WATERBEAR_AGENT_KEY"],
    "User-Agent": "WaterbearControlAgent/1.0",
    "Content-Type": "application/json",
}
opener = build_opener(NoRedirectHandler())


def call(path, payload=None, *, timeout=20, max_bytes=MAX_JSON_BYTES):
    data = None if payload is None else json.dumps(payload).encode()
    with opener.open(Request(base + path, headers=headers, data=data), timeout=timeout) as reply:
        raw = reply.read(max_bytes + 1)
    if len(raw) > max_bytes:
        raise RuntimeError(f"{path}: upstream response exceeded {max_bytes} bytes.")
    return json.loads(raw.decode("utf-8"))


def leave():
    for attempt in range(2):
        try:
            result = call("queue", {"action": "leave"}, timeout=17)
        except HTTPError as error:
            if attempt == 1 or error.code not in {502, 503, 504}:
                raise
        except (TimeoutError, ConnectionError, URLError) as error:
            if attempt == 1:
                raise
            if isinstance(error, URLError) and not isinstance(error.reason, OSError):
                raise
        else:
            if result.get("phase") != "idle":
                raise RuntimeError("Release was not confirmed.")
            return
        time.sleep(0.25)

state = call("status")
if state.get("state") not in {"READY", "LEASED"}:
    raise RuntimeError("Camera unavailable; stop.")
try:
    turn = call("queue", {"action": "join"})
    deadline = time.monotonic() + 90
    while turn["phase"] == "queued" and time.monotonic() < deadline:
        time.sleep(1)
        turn = call("queue", {"action": "status"})
    if turn["phase"] != "active":
        raise RuntimeError("No active turn.")

    state = call("status")
    if state.get("state") != "LEASED":
        raise RuntimeError("Camera unavailable; stop.")
    gain = state.get("controls", {}).get("gain")
    spec = next((s for s in state.get("control_specs", []) if s["name"] == "gain"), {})
    if type(gain) is int and type(spec.get("step")) is int and type(spec.get("max")) is int:
        target = gain + spec["step"]
        if spec.get("min", target) <= target <= spec["max"]:
            update = call("parameter", {"name": "gain", "value": target})
            if update["controls"]["gain"] != target:
                raise RuntimeError("Gain readback did not match.")

    capture = call("capture", {}, max_bytes=MAX_CAPTURE_JSON_BYTES)
    jpeg = base64.b64decode(capture["content"], validate=True)
    with Image.open(BytesIO(jpeg)) as image:
        if image.format != "JPEG" or image.size != (2592, 1944):
            raise RuntimeError("Capture is not a 2592×1944 JPEG.")
        image.verify()
    if hashlib.sha256(jpeg).hexdigest() != capture["sha256"]:
        raise RuntimeError("Capture checksum mismatch.")
    Path("waterbear-original.jpg").write_bytes(jpeg)
finally:
    leave()
```

- The turn is exclusive and lasts up to 60 seconds. `join` or a queue `status` poll returns `active` when it is your turn. After a fault or 503, stop hardware changes and run `leave()`. Retry only the same leave once after a transient transport failure or HTTP 502/503/504. Wait for release confirmation before joining again with the same key. If both attempts fail, report release as unconfirmed and allow the current turn to expire. On 401 or 403, get a valid key from the ticket owner. On 429, honor `Retry-After`. Queue: 20 requests per 10 seconds; parameter: 18 per 10 seconds; mode/capture: 6 each per 30 seconds per actor.
- Use exact control bounds and modes from `status`. `409 LEASE_REQUIRED` signals loss of the turn. Grab original frames with `capture`; `frame` serves a preview. `409 CAPTURE_MODE_REQUIRED` means capture cannot switch modes without the active turn.
- `first_sharp_frame_ts` is a frame timestamp (the first new frame after a turn begins), not a measure of focus. The owner can choose **Stop & revoke** at any time.
