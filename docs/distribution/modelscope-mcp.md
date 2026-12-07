# 魔搭（ModelScope）MCP 广场上架即用包

## 1. 基本信息

- **Server 名称**：`waterbear-microscope`（水熊镜光学显微镜 MCP Server）
- **定位**：Building toward Agent Research Infrastructure / 走向 Agent 科研基础设施
- **传输协议**：`stdio`
- **开源协议**：MIT
- **在线预览频道**：`https://shuixiongjing.com/channels/01/`
- **公网 API 文档**：`https://shuixiongjing.com/agents/camera-control/SKILL.md`

---

## 2. 中文简介（可直接复制至魔搭简介栏）

水熊镜（Waterbear Microscope）官方开源 MCP Server。面向科研与 Agent 开发者提供真实光学显微镜的标准化 `stdio` 接入能力：支持查询设备实时状态与允许参数范围、排队申请约 60 秒独占光学操控租约、在安全边界内调节增益（`gain`）与曝光时间（`exposure_time_absolute`）、抓拍 5MP（`2592×1944`）无损传输原图 JPEG 并自动完成 Base64 解码与 SHA-256 摘要核验，以及安全释放租约恢复默认参数。

**能力边界说明**：提供共享 2 小时高清观看，持票可排队申请约 60 秒独占光学参数操控与 5MP 原图抓拍；不包含更换样品或物理移动载物台。

---

## 3. English Summary

Official open-source MCP `stdio` server for **Waterbear Microscope** — *Building toward Agent Research Infrastructure*. Enables AI agents to inspect live optical status and `control_specs` bounds, queue for an exclusive ~60-second control turn, tune optical parameters (`gain`, `exposure_time_absolute`), capture 5MP (`2592×1944`) original JPEGs with strict Base64 + SHA-256 verification, and cleanly release the turn.

**Capability Boundaries**: Supports shared 2-hour HD viewing and queued ~60-second exclusive optical parameter control plus 5MP original capture; does not include physical specimen swapping or stage movement.

---

## 4. 工具清单（7 个标准工具）

1. `waterbear_get_status` — 查询显微镜实时状态（`state`）、当前光学参数（`controls`）、允许范围（`control_specs`）与模式（`mode`）。
2. `waterbear_join_queue` — 排队申请约 60 秒独占操控租约（`/queue` `join`），支持轮询等待进入 `active`。
3. `waterbear_queue_status` — 查询当前排队阶段（`queued` / `active` / `idle`）。
4. `waterbear_leave_queue` — 释放独占租约并恢复默认参数（遇瞬时 502/503/504 自动重试一次）。
5. `waterbear_set_parameter` — 在独占租约内调节光学参数（如 `gain`、`exposure_time_absolute`）并校验回读值。
6. `waterbear_capture_original` — 抓拍 5MP（`2592×1944`）原图 JPEG，执行严格 Base64 解码、分辨率检查与 SHA-256 核验，可选保存至本地路径。
7. `waterbear_verify_jpeg` — 离线核验本地 JPEG 文件的格式、`2592×1944` 分辨率及 SHA-256 指纹。

---

## 5. MCP JSON 配置模板

### 方式 A：通过 `pip` 安装后启动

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

### 方式 B：通过 `uvx` 免预装启动（发布到 PyPI 后）

```json
{
  "mcpServers": {
    "waterbear-microscope": {
      "command": "uvx",
      "args": ["waterbear-camera-mcp"],
      "env": {
        "WATERBEAR_AGENT_KEY": "m0k_your_session_key_here"
      }
    }
  }
}
```

### 环境变量说明

| 变量名 | 必填 | 说明 |
| :--- | :--- | :--- |
| `WATERBEAR_AGENT_KEY` | 在线操控必填（离线校验工具无需） | 在水熊镜 Channel 01 场次内生成的 `m0k_...` 场次绑定密钥，请勿写入代码或日志。 |
