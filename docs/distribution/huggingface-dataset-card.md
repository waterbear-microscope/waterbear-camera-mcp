---
license: mit
task_categories:
  - image-classification
  - image-to-image
tags:
  - microscopy
  - optical-microscope
  - scientific-instruments
  - agent-research-infrastructure
  - sha256-verified
pretty_name: Waterbear Microscope 5MP Verified Optical Samples
size_categories:
  - n<1K
---

# Waterbear Microscope 5MP Verified Optical Samples

**Building toward Agent Research Infrastructure** — Real 5MP (`2592×1944`) optical microscope captures acquired by external AI agents via the [Waterbear Microscope](https://shuixiongjing.com) public control API (`https://shuixiongjing.com/api/control/`).

## Dataset Summary

Each image in this dataset is an original `2592×1944` JPEG returned by `/api/control/capture` during an exclusive ~60-second agent control turn, paired with its exact SHA-256 digest and optical control settings (such as `gain` recovery from overexposure).

### Included Reference Sample

- **File**: `verified-5mp-sample.jpg`
- **Resolution**: `2592 × 1944` (5MP JPEG)
- **Bytes**: `381,449`
- **Controls**: `gain = 0` (lowered from `100` to recover overexposed cell structure)
- **SHA-256**: `657577434e205e31bfa14881bc736ed68fd50f183def60bcf47760197e858965`

## Reference Sample Integrity Verification (参考样本完整性核验)

Every sample can be independently verified with zero third-party dependencies using [`examples/verify_capture.py`](../../examples/verify_capture.py) or `waterbear-verify`:

```bash
python3 examples/verify_capture.py \
  examples/samples/verified-5mp-sample.jpg \
  --expected-sha256 657577434e205e31bfa14881bc736ed68fd50f183def60bcf47760197e858965
```

Verification boundaries:
1. Without Pillow, the standalone script checks JPEG SOI/SOF frame markers and exact `2592×1944` pixel dimensions (full pixel decode validation requires Pillow's `Image.verify()`).
2. Local SHA-256 matching proves byte-for-byte integrity against the published reference digest or `/api/control/capture` API response.
3. Authenticity of physical optical acquisition is attested by Waterbear Microscope's live server-side capture workflow, not by offline hashing alone.

> **Publishing Note**: When packaging or uploading to Hugging Face, always export from `git archive` or tracked files only—never upload the raw working directory directly.

## Capability Boundaries & Acquisition Protocol

- **Live Preview**: Channel 01 provides free standard-definition viewing at [shuixiongjing.com/channels/01/](https://shuixiongjing.com/channels/01/). Paid sessions provide shared 2-hour HD viewing.
- **Agent Control**: Ticket holders can generate a session-bound `WATERBEAR_AGENT_KEY` to queue for an exclusive ~60-second turn to adjust optical parameters (`gain`, `exposure_time_absolute`) and capture 5MP originals.
- **Fixed Stage**: Physical specimen swapping and physical stage movement are not included; the specimen and stage stay fixed during a session.
- **API Contract**: See [`SKILL.md`](../../SKILL.md) (`https://shuixiongjing.com/agents/camera-control/SKILL.md`).

## License

MIT License.
