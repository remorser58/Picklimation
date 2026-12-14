# Picklimation · Pickle2api (피클동화 · 피클쫀쿠)

[English](../../README.md) · **한국어** | [日本語](README.ja.md) | [简体中文](README.zh-CN.md)

**Picklimation (Pickle2api · 피클동화 · 피클2api)**는 [피클 (`pickle.com`, `com.pickle.client`)](https://www.pickle.com/)을 **OpenAI 호환 로컬 HTTP API (`/v1/chat/completions`, `/v1/responses`)** 와 **로컬·원격 MCP 서버**로 노출하는 Python 3.10+ 표준 라이브러리 기반 브릿지입니다.

- **macOS 데스크톱 제어 (`--backend macos`)**: `Pickle.app` Accessibility(JXA stdin 파이프)를 통해 프롬프트를 전달하고 응답 완료를 확인합니다.
- **Android / DroidPod 제어 (`--backend droid`)**: 로컬 `adb` 또는 [DroidPod](https://github.com/remorser58/droidpod) 원격 MCP로 `com.pickle.client` UI를 안전하게 조회하고 요청을 보냅니다.
- **로컬 MCP 조작 (`python3 -B client.py mcp`)**: `pickle_device_status`, `pickle_device_observe`, `pickle_device_control`, `pickle_device_send` 및 `--workspace` 기반 `pickle_workspace_*` 도구로 로컬 프로젝트 파일·디바이스를 함께 다룹니다.
- **안전 가드**: 결제·예약·주문·통화 승인 팝업(`action_approval_required`)은 절대 자동 승인하지 않으며, 타임아웃/중단 시 중복 전송하지 않고 `uncertain`으로 보류합니다.
