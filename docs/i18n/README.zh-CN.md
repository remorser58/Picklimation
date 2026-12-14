# Picklimation · Pickle2api (简体中文)

[English](../../README.md) · [한국어](README.ko.md) · [日本語](README.ja.md) | **简体中文**

**Picklimation (Pickle2api)** 使用纯 Python 3.10+ 标准库将 [Pickle (`pickle.com`, `com.pickle.client`)](https://www.pickle.com/) 暴露为本地 OpenAI 兼容 HTTP/1.1 API (`/v1/chat/completions`, `/v1/responses`) 与本地/远程 MCP 网关。

## 核心能力
- **macOS 桌面端 (`--backend macos`)**: 通过 Accessibility (JXA stdin 管道) 控制 `Pickle.app`。
- **Aside / Chrome CDP 浏览器 (`--backend aside` / `--backend cdp`)**: 复用已登录的 Aside 浏览器配置文件或本机回环 CDP WebSocket 会话连接 `pickle.com`。
- **Android / DroidPod (`--backend droid`)**: 支持本地 `adb` 与远程认证 `DroidPod` MCP。
- **安全门控 (`action_approval_required`)**: 严禁自动点击支付、预订、退订或通话确认弹窗，异常中断时锁定状态避免重复发送。

```sh
python3 -B pickle2api.py
python3 -B -m unittest discover -s tests -v
```
