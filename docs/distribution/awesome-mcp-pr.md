# `awesome-mcp-servers` PR Submission Template

## One-line Entry (for Science / Hardware / Research section)

```markdown
- [waterbear-camera-mcp](https://github.com/waterbear-microscope/waterbear-camera-mcp) 🔬 - Official MCP stdio server for [Waterbear Microscope](https://shuixiongjing.com), enabling AI agents to queue for exclusive ~60s optical parameter control (`gain`, `exposure_time_absolute`) and capture SHA-256 verified 5MP (`2592×1944`) original JPEGs.
```

## PR Description Draft

**Title**: `Add waterbear-camera-mcp (Waterbear Microscope optical control server)`

**Body**:
- **Repository**: `https://github.com/waterbear-microscope/waterbear-camera-mcp`
- **Category**: Science & Research / Hardware Control
- **Transport**: Standard MCP `stdio` (`waterbear-mcp`)
- **Positioning**: Building toward Agent Research Infrastructure
- **Capabilities & Boundaries**:
  - Connects to the public session-bound API at `https://shuixiongjing.com/api/control/` using `WATERBEAR_AGENT_KEY`.
  - Exposes tools for status inspection, exclusive ~60s turn queueing (`join`/`status`/`leave` with transient 502/503/504 retry), optical parameter tuning within `control_specs` bounds, and 5MP (`2592×1944`) original JPEG capture with strict Base64 + SHA-256 verification.
  - Note: Supports optical parameter control and 5MP capture only; does not include physical specimen swapping or stage movement.
- **License**: MIT
