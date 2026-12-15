# Picklimation · Pickle2api (English Reference)

[English](../../README.md) · [한국어](README.ko.md) · [日本語](README.ja.md) | [简体中文](README.zh-CN.md)

**Picklimation (Pickle2api)** turns [Pickle (`pickle.com`, `com.pickle.client`)](https://www.pickle.com/) into a local OpenAI-compatible HTTP/1.1 API (`/v1/chat/completions`, `/v1/responses`) and local/remote MCP gateway using only the Python 3.10+ standard library.

## Connection requirements

For local ADB, select ADB Keyboard (`com.android.adbkeyboard/.AdbIME`) on the intended device. The bridge checks the entered text before sending. Use DroidPod if you cannot enable that keyboard.

Browser modes are experimental. The public homepage is a download page. Use `--url` only with a signed-in chat on the provider’s domain that exposes author roles, a Send button and generation state. Check `status` before sending. CDP selects a debugging port, so use a separate port for each account.

Start the server, then run `python3 -B pickle2api.py status` in a second terminal. If `ready` is false, follow the returned `hint`. A connector needs an active worker polling for jobs.

- `macos`: `/Applications/Pickle.app` via `osascript` JXA Accessibility pipes (`--app-path` override supported).
- `aside`: Signed-in Aside Browser profile via `aside mcp --profile <UUID>`.
- `cdp`: Signed-in Chrome/Chromium session over loopback Chrome DevTools WebSocket (`--cdp-port`, `--chrome-profile`).
- `droid`: Local Android `adb` UIAutomator (`--adb-serial`) or remote [DroidPod](https://github.com/remorser58/droidpod) MCP (`--droidpod-url`, `--droidpod-key-file`).
- `connector`: Remote worker / MCP queue with long-polling `reserve(wait=0..25)`, optional `--workspace` manipulation, and macOS `sandbox-exec`.

## Quick Setup & Verification

```sh
python3 -B pickle2api.py setup --backend aside --aside-profile "$ASIDE_UUID" --url "$CHAT_URL"
python3 -B pickle2api.py serve
python3 -B pickle2api.py status
python3 -B pickle2api.py doctor
python3 -B -m unittest discover -s tests -v
```
