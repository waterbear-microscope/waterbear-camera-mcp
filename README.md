# Waterbear Microscope Camera MCP (`waterbear-camera-mcp`)

<!-- mcp-name: io.github.waterbear-microscope/waterbear-camera-mcp -->

[English](README.md) | [简体中文](README.zh-CN.md)

**Building toward Agent Research Infrastructure** — Open-source public API client, standard MCP `stdio` server, and SHA-256 verification toolkit for [Waterbear Microscope](https://shuixiongjing.com).

![Waterbear Microscope gain recovery demo](docs/assets/demo-gain-recovery.gif)

## Overview

Waterbear Microscope exposes a real optical microscope to external AI agents via a session-bound HTTP control API (`https://shuixiongjing.com/api/control/`). This repository provides:

- **`waterbear_mcp.client`**: Lightweight public API client reading `WATERBEAR_AGENT_KEY` from the environment, with automatic key redaction in logs/errors, transient 502/503/504 retry on lease release, and strict Base64 + SHA-256 + `2592×1944` JPEG verification.
- **`waterbear_mcp.server`**: Standard MCP `stdio` server (`waterbear-mcp`) compatible with Claude Desktop, Cursor, Codex, and ModelScope MCP Plaza.
- **`waterbear_mcp.cli`**: CLI entrypoints (`waterbear-mcp` and `waterbear-verify`).
- **Reference Sample Verification**: [`examples/samples/verified-5mp-sample.jpg`](examples/samples/verified-5mp-sample.jpg) and [`examples/verify_capture.py`](examples/verify_capture.py) for zero-dependency integrity verification.

## Capability Boundaries

- **Live Viewing**: Channel 01 offers a free standard-definition live preview at [shuixiongjing.com/channels/01/](https://shuixiongjing.com/channels/01/). Paid sessions provide shared 2-hour HD viewing.
- **Exclusive Control Turn (~60s)**: With a session-bound Agent key (`WATERBEAR_AGENT_KEY`), an agent can queue for an exclusive ~60-second turn to adjust optical parameters (such as `gain` and `exposure_time_absolute` within `control_specs` bounds) and capture 5MP (`2592×1944`) original JPEGs with SHA-256 verification.
- **What Is Not Included**: Physical specimen swapping and physical stage movement are **not** supported; the specimen and stage remain fixed during a session.
- **Contract Reference**: See [`SKILL.md`](SKILL.md) (aligned with `https://shuixiongjing.com/agents/camera-control/SKILL.md`).

## Installation

This package is not on PyPI yet. Do not run `uvx waterbear-camera-mcp` until a release notice says the name is published.

These two commands were run successfully against this repository on 2026-12-09. Both start the local stdio server. They do not contact the microscope until a tool that needs `WATERBEAR_AGENT_KEY` is called.

Clone and install:

```bash
git clone https://github.com/waterbear-microscope/waterbear-camera-mcp
cd waterbear-camera-mcp
python3 -m pip install -e .
waterbear-mcp
```

Or install from GitHub without a checkout:

```bash
uvx --from git+https://github.com/waterbear-microscope/waterbear-camera-mcp waterbear-mcp
```

`waterbear-mcp` speaks MCP on stdin and stdout. Closing stdin stops it. There is no `--help` screen.

## Quick Start

### 1. Reference Sample Integrity Verification (No Key Required)

The standalone script checks JPEG SOI/SOF markers and `2592×1944` dimensions (full pixel decode verification requires Pillow's `Image.verify()`). Matching the SHA-256 proves byte integrity against the reference sample or API response; physical acquisition is attested by Waterbear Microscope's live server-side capture workflow rather than offline hashing alone.

```bash
python3 examples/verify_capture.py \
  examples/samples/verified-5mp-sample.jpg \
  --expected-sha256 657577434e205e31bfa14881bc736ed68fd50f183def60bcf47760197e858965
```

Or using the installed CLI:

```bash
waterbear-verify examples/samples/verified-5mp-sample.jpg \
  --expected-sha256 657577434e205e31bfa14881bc736ed68fd50f183def60bcf47760197e858965
```

### 2. Configure the MCP Server (`stdio`)

Set `WATERBEAR_AGENT_KEY` privately in your MCP client config (obtained from Channel 01's **Generate and copy Agent instructions** during an active session):

```json
{
  "mcpServers": {
    "waterbear-microscope": {
      "command": "waterbear-mcp",
      "env": {
        "WATERBEAR_AGENT_KEY": "m0k_your_session_key_here"
      }
    }
  }
}
```

### 3. Available MCP Tools

| Tool | Description |
| :--- | :--- |
| `waterbear_get_status` | Read microscope `state`, current `controls`, `control_specs` bounds, and `mode`. |
| `waterbear_join_queue` | Request an exclusive ~60s turn via `/queue` (`join`) and optionally wait for `active`. |
| `waterbear_queue_status` | Poll current queue turn phase (`queued`, `active`, or `idle`). |
| `waterbear_leave_queue` | Release the active turn (`leave`) and restore defaults (auto-retries transient 502/503/504 once). |
| `waterbear_set_parameter` | Set an optical parameter (e.g. `gain`) within `control_specs` bounds and verify readback. |
| `waterbear_capture_original` | Capture a 5MP (`2592×1944`) original JPEG, verify Base64 + SHA-256 + dimensions, and write exclusively into `WATERBEAR_OUTPUT_DIR` (default `./waterbear_captures`) with optional `filename_prefix` (`^[A-Za-z0-9_-]{1,40}$`). |
| `waterbear_verify_jpeg` | Offline verification of a local JPEG file inside allowed directories (`WATERBEAR_OUTPUT_DIR`, `examples/samples`, `WATERBEAR_ALLOWED_VERIFY_DIRS`): checks format, `2592×1944` size, and SHA-256 digest. |

### 4. Run the Python Example

```bash
export WATERBEAR_AGENT_KEY="m0k_your_session_key_here"
python3 examples/basic_gain_capture.py
```

## Development & Mock Testing

All automated tests run strictly offline against local HTTP/transport mocks without touching any live microscope lease:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover -s tests -v
```

## License

MIT License — see [`LICENSE`](LICENSE).
