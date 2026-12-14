# Picklimation · Pickle2api (English Reference)

[English](../../README.md) · [한국어](README.ko.md) · [日本語](README.ja.md) | [简体中文](README.zh-CN.md)

**Picklimation (Pickle2api)** turns [Pickle (`pickle.com`, `com.pickle.client`)](https://www.pickle.com/) into a local OpenAI-compatible HTTP/1.1 API (`/v1/chat/completions`, `/v1/responses`) and local/remote MCP gateway using only the Python 3.10+ standard library.

## Supported Transports

- `macos`: `/Applications/Pickle.app` via `osascript` JXA Accessibility pipes (`--app-path` override supported).
- `aside`: Signed-in Aside Browser profile via `aside mcp --profile <UUID>`.
- `cdp`: Signed-in Chrome/Chromium session over loopback Chrome DevTools WebSocket (`--cdp-port`, `--chrome-profile`).
- `droid`: Local Android `adb` UIAutomator (`--adb-serial`) or remote [DroidPod](https://github.com/remorser58/droidpod) MCP (`--droidpod-url`, `--droidpod-key-file`).
- `connector`: Remote worker / MCP queue with long-polling `reserve(wait=0..25)`, optional `--workspace` manipulation, and macOS `sandbox-exec`.

## Quick Setup & Verification

```sh
python3 -B pickle2api.py setup --backend aside --aside-profile <UUID>
python3 -B pickle2api.py serve
python3 -B pickle2api.py status
python3 -B pickle2api.py doctor
python3 -B -m unittest discover -s tests -v
```
