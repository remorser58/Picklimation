# Picklimation · Pickle2api (핔동화) 简体中文

[English](../../README.md) · [한국어](README.ko.md) · [日本語](README.ja.md) | **简体中文**

**Picklimation (Pickle2api)** 使用纯 Python 3.10+ 标准库将 [Pickle (`pickle.com`, `com.pickle.client`)](https://www.pickle.com/) 暴露为本地 OpenAI 兼容 HTTP/1.1 API (`/v1/chat/completions`, `/v1/responses`) 与本地/远程 MCP 网关。 可通过 [pickle2cli.py](../skills/pickle-cli/SKILL.md) 从终端提交问题和文件。 在 Windows 上，请在 PowerShell 中用 `python` 代替 `python3`，并参阅 [Windows 设置指南](../../README.md#windows-quick-start)。Pickle.app、iPhone 镜像和工作区命令执行仅适用于 macOS。

## 核心能力
- **macOS 桌面端 (`--backend macos`)**: 通过 Accessibility (JXA stdin 管道) 控制 `Pickle.app`。
- 浏览器连接为实验功能。官网没有聊天输入框，请通过 `--url` 指定实际聊天页面。本地 ADB 需要在目标设备上选择 ADB Keyboard。
- **Android / DroidPod (`--backend droid`)**: 支持本地 `adb` 与远程认证 `DroidPod` MCP。
- **安全门控 (`action_approval_required`)**: 严禁自动点击支付、预订、退订或通话确认弹窗，异常中断时锁定状态避免重复发送。

```sh
python3 -B pickle2api.py
python3 -B -m unittest discover -s tests -v
```
