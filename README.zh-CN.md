# 水熊镜 MCP Server 与开源客户端（`waterbear-camera-mcp`）

[English](README.md) | [简体中文](README.zh-CN.md)

**走向 Agent 科研基础设施（Building toward Agent Research Infrastructure）** —— [水熊镜（Waterbear Microscope）](https://shuixiongjing.com) 的公开开源客户端、标准 MCP `stdio` 服务端与 5MP 原图 SHA-256 核验工具包。

![水熊镜增益恢复过曝显微画面演示](docs/assets/demo-gain-recovery.gif)

## 项目简介

水熊镜通过与场次绑定的公网控制 API（`https://shuixiongjing.com/api/control/`），向外部 Agent 开放真实光学显微镜的实时观测与参数操控能力。本仓库包含：

- **`waterbear_mcp.client`**：轻量级公网 API 客户端，从环境变量 `WATERBEAR_AGENT_KEY` 读取密钥，日志与报错自动脱敏，支持 `leave` 瞬时 502/503/504 自动重试，以及严格 Base64 + SHA-256 + `2592×1944` JPEG 校验。
- **`waterbear_mcp.server`**：标准 MCP `stdio` 服务端（`waterbear-mcp`），可直接接入 Claude Desktop、Cursor、Codex 与魔搭（ModelScope）MCP 广场。
- **`waterbear_mcp.cli`**：命令行工具（`waterbear-mcp` 启动服务；`waterbear-verify` 校验原图 SHA-256）。
- **参考样本完整性核验**：[`examples/samples/verified-5mp-sample.jpg`](examples/samples/verified-5mp-sample.jpg) 与零第三方依赖的 [`examples/verify_capture.py`](examples/verify_capture.py)。

## 能力边界说明

- **观看与场次**：频道 01 提供免费标清实时预览（[shuixiongjing.com/channels/01/](https://shuixiongjing.com/channels/01/)）；持票场次支持共享 2 小时高清观看。
- **独占操控租约（约 60 秒）**：持票人可在场次内生成与场次绑定的 Agent 密钥（`WATERBEAR_AGENT_KEY`），排队申请约 60 秒的独占光学参数操控（如在 `control_specs` 范围内调节 `gain`、`exposure_time_absolute`）与 5MP（`2592×1944`）原图抓拍及 SHA-256 核验。
- **能力边界**：**不包含**更换样品或物理移动载物台；场次期间样品与载物台保持固定。
- **公网接口契约**：详见 [`SKILL.md`](SKILL.md)（与 `https://shuixiongjing.com/agents/camera-control/SKILL.md` 保持一致）。

## 安装

这个包还没有发布到 PyPI。在发布说明写出包名可用之前，不要运行 `uvx waterbear-camera-mcp`。

下面两条命令已在 2026-12-09 对这个仓库实测通过。它们只启动本地 stdio 服务；在调用需要 `WATERBEAR_AGENT_KEY` 的工具之前，不会连接显微镜。

克隆后安装：

```bash
git clone https://github.com/waterbear-microscope/waterbear-camera-mcp
cd waterbear-camera-mcp
python3 -m pip install -e .
waterbear-mcp
```

不检出目录，直接从 GitHub 安装：

```bash
uvx --from git+https://github.com/waterbear-microscope/waterbear-camera-mcp waterbear-mcp
```

`waterbear-mcp` 通过标准输入输出提供 MCP。关闭标准输入后进程退出。没有 `--help` 页面。

## 快速开始

### 1. 参考样本完整性核验（无需密钥）

说明：无 Pillow 时独立脚本仅校验 JPEG SOI/SOF 头部标记与 `2592×1944` 尺寸（完整像素解码校验需借助 Pillow 的 `Image.verify()`）；本地 SHA-256 比对证明文件与公开参考样本或接口返回字节一致；真实光学设备拍摄来源由水熊镜服务端实时抓拍流程背书，而非仅靠离线哈希单独证明。

```bash
python3 examples/verify_capture.py \
  examples/samples/verified-5mp-sample.jpg \
  --expected-sha256 657577434e205e31bfa14881bc736ed68fd50f183def60bcf47760197e858965
```

或使用安装后的 CLI：

```bash
waterbear-verify examples/samples/verified-5mp-sample.jpg \
  --expected-sha256 657577434e205e31bfa14881bc736ed68fd50f183def60bcf47760197e858965
```

### 2. 配置 MCP Server（`stdio`）

在支持 MCP 的客户端（Claude Desktop / Cursor / Codex / 魔搭等）中配置，并通过环境变量传入场次密钥：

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

### 3. MCP 工具列表

| 工具名称 | 功能说明 |
| :--- | :--- |
| `waterbear_get_status` | 查询显微镜状态（`state`）、当前光学参数（`controls`）、允许范围（`control_specs`）与模式。 |
| `waterbear_join_queue` | 申请约 60 秒独占操控租约（`/queue` `join`），可选轮询等待进入 `active`。 |
| `waterbear_queue_status` | 轮询当前排队阶段（`queued` / `active` / `idle`）。 |
| `waterbear_leave_queue` | 释放独占租约（`leave`）并恢复默认参数（遇 502/503/504 或瞬时网络异常自动重试一次）。 |
| `waterbear_set_parameter` | 在独占租约内修改光学参数（如 `gain`），并校验回读值。 |
| `waterbear_capture_original` | 抓拍 5MP（`2592×1944`）原图 JPEG，严格校验 Base64、SHA-256 与分辨率，并排他写入受控目录（`WATERBEAR_OUTPUT_DIR` 或 `./waterbear_captures`），支持可选 `filename_prefix`（`^[A-Za-z0-9_-]{1,40}$`）。 |
| `waterbear_verify_jpeg` | 离线核验允许目录（`WATERBEAR_OUTPUT_DIR`、`examples/samples`、`WATERBEAR_ALLOWED_VERIFY_DIRS`）内本地 JPEG 文件的格式、`2592×1944` 分辨率与 SHA-256 摘要。 |

### 4. 运行端到端 Python 示例

```bash
export WATERBEAR_AGENT_KEY="m0k_your_session_key_here"
python3 examples/basic_gain_capture.py
```

## 本地测试（纯 Mock，不触发真机租约）

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest discover -s tests -v
```

## 开源协议

MIT License — 详见 [`LICENSE`](LICENSE)。
