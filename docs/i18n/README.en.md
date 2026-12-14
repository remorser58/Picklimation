# Picklimation · Pickle2api

[README.md](../../README.md) · [한국어](README.ko.md) · [日本語](README.ja.md) · [简体中文](README.zh-CN.md)

**Picklimation (Pickle2api)** is a zero-dependency Python 3.10+ local OpenAI-compatible HTTP gateway (`/v1/chat/completions`, `/v1/responses`) and local/remote MCP server for [Pickle (`pickle.com`, `com.pickle.client`)](https://www.pickle.com/), supporting macOS `Pickle.app` Accessibility automation, Android `adb` / `DroidPod` Remote MCP, bounded workspace file tools, and strict payment/action confirmation gates.

```sh
python3 -B pickle2api.py setup --backend macos
python3 -B pickle2api.py serve
```

See [API.md](../../API.md), [OPERATIONS.md](../../OPERATIONS.md), and [WORKSPACE.md](../../WORKSPACE.md) for contracts and safety guarantees.
