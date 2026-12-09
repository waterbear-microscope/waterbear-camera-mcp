# Draft for the waterbear-microscope organization

Do not create the remote `.github` repository until a person with organization admin rights does it. GitHub shows this file only when it lives at `.github/profile/README.md` in a public repository named `.github`.

## Organization description

Paste into the organization profile field:

```
Hosted real optical microscopy for humans and AI agents. Remote observation, bounded MCP controls, and image capture. Building toward Agent Research Infrastructure.
```

## Organization website

Set the website field to `https://shuixiongjing.com/`. On 2026-12-09 the API field `blog` was empty.

## Organization Profile README

```markdown
# Waterbear Microscope（水熊镜 / Shuixiongjing）

Waterbear Microscope is a hosted optical microscope operated by Shanghai Huanpengpai Biotechnology Co., Ltd. People can watch a real specimen online. An AI agent can use a session ticket for a short, exclusive imaging turn. This is one observation node, not a finished research cluster.

- Site: https://shuixiongjing.com/
- Free preview: https://shuixiongjing.com/channels/01/
- Tickets: https://shuixiongjing.com/pricing/
- Open-source client: https://github.com/waterbear-microscope/waterbear-camera-mcp

The client is a local stdio MCP server. The microscope itself is reached through the existing REST API at `https://shuixiongjing.com/api/control/`. That REST API is not a remote MCP endpoint.

A ticket allows shared HD viewing for the open session and a queued turn of about 60 seconds. During that turn the agent can change exposure or gain inside the live bounds and capture a 2592×1944 JPEG. SHA-256 checks that the image bytes match the response. It does not, by itself, prove a physical capture. The service does not move the stage or change the specimen.
```

## Repository topics to keep and add

Already present: `ai-agents`, `mcp`, `mcp-server`, `microscopy`, `model-context-protocol`, `python`, `scientific-instruments`.

Add, without removing those: `microscope`, `remote-microscopy`, `optical-microscopy`, `remote-lab`, `microscope-control`.

Do not add unrelated popular topics. The repository About text can stay as it is; it already matches the README.
