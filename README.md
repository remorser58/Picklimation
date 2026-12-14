# Picklimation · Pickle2api (피클동화)

**English** | [한국어](docs/i18n/README.ko.md) | [日本語](docs/i18n/README.ja.md) | [简体中文](docs/i18n/README.zh-CN.md)

**Picklimation (Pickle2api · 피클동화 · 피클쫀쿠)** exposes [Pickle (`pickle.com`, `com.pickle.client`)](https://www.pickle.com/) as a **local OpenAI-compatible HTTP API (`/v1/chat/completions`, `/v1/responses`)** and a **local/remote MCP server** with safe macOS desktop Accessibility, Android ADB / [DroidPod](https://github.com/remorser58/droidpod), and bounded workspace manipulation — powered purely by Python 3.10+ standard library.

Related sibling projects:
- [Bot Hub (`bothub`)](https://github.com/remorser58/bothub): Unified local orchestrator and shared agent threads across providers and external bots.
- [Keyrimation · Keyring2api (키링동화)](https://github.com/remorser58/Keyrimation): Keyring local API & MCP bridge.
- [Musemation · Muse2api (뮺동화)](https://github.com/remorser58/Musemation): Meta Muse local API & MCP bridge.
- [Duetomation · Duet2api (듓동화)](https://github.com/remorser58/Duetomation): Claude Duet local API & MCP bridge.

## Start in terminal

```sh
python3 -B pickle2api.py
```

Non-interactive setup & serve examples:

```sh
# 1) macOS Pickle.app Accessibility bridge + local workspace MCP
python3 -B pickle2api.py setup --backend macos --workspace /abs/path/to/project --allow-write
python3 -B pickle2api.py serve

# 2) Android (ADB or DroidPod Remote MCP)
python3 -B pickle2api.py setup --backend droid --droidpod-url https://phone.example.com/mcp --droidpod-key-file ~/.picklimation/droidpod.key
python3 -B pickle2api.py serve

# 3) Connector / Remote Worker mode (macOS & Linux)
python3 -B pickle2api.py setup --backend connector --workspace /abs/path/to/project --allow-write --allow-exec
python3 -B pickle2api.py serve
```

## Owner HTTP API & OpenAI Clients (`http://127.0.0.1:8085/v1`)

| Setting | Value |
|---|---|
| Base URL | `http://127.0.0.1:8085/v1` |
| Model ID | `pickle2api` or `picklimation` |
| Owner Key | `~/.picklimation/owner.key` |
| Endpoints | `/v1/chat/completions`, `/v1/responses`, `/v1/jobs`, `/v1/accounts`, `/v1/readiness`, `/v1/capabilities`, `/v1/device/*` |

## Local MCP Manipulation (`python3 -B client.py mcp`)

Generate the MCP config snippet with `python3 -B config.py omp`:
- **Device inspection & safe control**: `pickle_device_status`, `pickle_device_observe`, `pickle_device_control`, `pickle_device_send`
- **Queue tools**: `picklimation_submit`, `picklimation_get`, `picklimation_cancel`, `picklimation_runs`, `picklimation_accounts`, `picklimation_quota`
- **Bounded workspace tools** (when `--workspace` is enabled): `pickle_workspace_list`, `pickle_workspace_read`, `pickle_workspace_search`, `pickle_workspace_write`, `pickle_workspace_edit`, etc.
- **Safety guarantee**: Picklimation **never** auto-clicks payment, order, booking, subscription-cancel, or call-confirmation prompts (`action_approval_required`).

## Offline Verification

```sh
python3 -B -m unittest discover -s tests -v
python3 -B tools/build_release.py --output /tmp/picklimation-dist
```
