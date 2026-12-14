# Picklimation · Pickle2api (피클동화 · 피클쫀쿠)

[English](../../README.md) · **한국어** | [日本語](README.ja.md) | [简体中文](README.zh-CN.md)

**Picklimation(Pickle2api · 피클동화 · 피클쫀쿠)**는 [피클(`pickle.com`, `com.pickle.client`)](https://www.pickle.com/)을 **로컬 OpenAI 호환 HTTP/1.1 API(`/v1/chat/completions`, `/v1/responses`)** 와 **로컬·원격 MCP 게이트웨이**로 연결하는 순수 Python 3.10+ 표준 라이브러리 프로젝트입니다. 별도 Node/npm/외부 패키지 설치 없이 macOS와 Linux에서 바로 실행할 수 있습니다.

이 프로젝트는 [MIT 라이선스](LICENSE)로 배포됩니다. 관련 형제 저장소:
- [Bot Hub (`bothub`)](https://github.com/remorser58/bothub): 여러 2API 제공자와 봇을 하나의 로컬 작업 큐 및 공유 스레드로 통합하는 오케스트레이터
- [Keyrimation · Keyring2api (키링동화)](https://github.com/remorser58/Keyrimation): 키링(`com.ilevit.pmf.pepper`) 로컬 API 및 MCP 브릿지
- [Musemation · Muse2api (뮺동화)](https://github.com/remorser58/Musemation): Meta Muse 로컬 API 및 MCP 브릿지
- [Duetomation · Duet2api (듓동화)](https://github.com/remorser58/Duetomation): Claude Duet 로컬 API 및 MCP 브릿지

---

## 1. 지원하는 5가지 연결 백엔드

| 백엔드 (`--backend`) | 대상 환경 | 전달 방식 | 특징 |
|---|---|---|---|
| `macos` | macOS `Pickle.app` (`com.pickle.client`) | `osascript` JXA stdin 파이프 (Accessibility) | 명령 인자(argv)로 프롬프트를 노출하지 않음 |
| `aside` | Aside Browser (`pickle.com`) | `aside mcp --profile <UUID>` stdio JSON-RPC | 이미 로그인한 Aside 프로필에 전용 탭 1개만 연결 |
| `cdp` | Chrome / Chromium (`pickle.com`) | `127.0.0.1:<cdp-port>` HTTP + RFC 6455 WebSocket | 이미 열린 Chrome 디버깅 세션 직접 제어 |
| `droid` | Android `com.pickle.client` | 로컬 `adb` UIAutomator 또는 원격 DroidPod MCP | USB 디버깅 및 폰 원격 제어 모두 지원 |
| `connector` | 원격 워커 / OMP / CLI | HTTP/1.1 & MCP 장기 폴링 (`wait=0..25`) | `--workspace` 파일 편집 및 `sandbox-exec` 지원 |

---

## 2. 터미널에서 바로 시작하기 (대화형 마법사)

저장소 폴더에서 아래 명령을 실행하면 현재 Mac/Linux에 설치된 `Pickle.app`, 실행 중인 Aside 프로필(`aside host profiles --json`), 열려 있는 Chrome CDP 포트(`9222`/`9223`), 연결된 ADB 안드로이드 기기를 자동으로 탐색해 선택 메뉴를 띄웁니다.

```sh
python3 -B pickle2api.py
```

- 기본 포트(`8085` 소유자 API, `8086` 커넥터)가 이미 사용 중이면 빈 포트를 자동으로 찾아 변경·저장할 수 있습니다.
- 설정이 완료되면 `~/.picklimation/api-product.json`(`0600`)과 `~/.picklimation/jobs.sqlite3`(SQLite WAL)이 생성되고 서버가 시작됩니다.
- 별도 상태 폴더가 필요하면 `--home ~/.picklimation-work` 옵션을 모든 명령에 함께 전달하세요.

---

## 3. 자동화 / 비대화형 CLI 설정 (`setup` + `serve`)

### A. macOS `Pickle.app` 데스크톱 제어
```sh
python3 -B pickle2api.py setup --backend macos --workspace /abs/path/to/project --allow-write
python3 -B pickle2api.py serve
```
처음 제어 시 `시스템 설정 > 개인정보 보호 및 보안 > 손쉬운 사용 / 자동화`에서 터미널 권한을 허용하세요.

### B. 이미 로그인된 Aside Browser 프로필 연결 (`--backend aside`)
```sh
aside host profiles --json
python3 -B pickle2api.py setup --backend aside --aside-profile <ASIDE_UUID>
python3 -B pickle2api.py serve
```
- 다른 탭의 주소·쿠키·저장된 비밀번호는 절대 읽지 않으며, 전용 탭 1개만 열어 종료 시 자동으로 닫습니다.
- 로그인이 풀렸거나 직접 확인이 필요한 상태가 되면 `show()`로 해당 탭을 전면으로 안내합니다.

### C. Google Chrome CDP 웹 연결 (`--backend cdp`)
```sh
# 예: Chrome 디버깅 포트 실행 후
python3 -B pickle2api.py setup --backend cdp --cdp-port 9222 --chrome-profile "Profile 1"
python3 -B pickle2api.py serve
```
- `127.0.0.1` 루프백 CDP 주소만 허용하며 외부 웹소켓 호스트는 차단합니다.

### D. Android (`adb` 또는 원격 DroidPod MCP)
```sh
# 로컬 USB ADB
python3 -B pickle2api.py setup --backend droid --adb-serial <DEVICE_SERIAL>
python3 -B pickle2api.py serve

# 원격 DroidPod MCP (HTTPS + 0600 키 파일)
python3 -B pickle2api.py setup --backend droid \
  --droidpod-url https://phone.example.com/mcp \
  --droidpod-key-file ~/.picklimation/droidpod.key
python3 -B pickle2api.py serve
```

### E. 원격 커넥터 / 워커 풀 모드 (`--backend connector`)
```sh
python3 -B pickle2api.py setup --backend connector --workspace /abs/path/to/project --allow-write --allow-exec
python3 -B pickle2api.py serve
```

---

## 4. OpenAI 호환 HTTP/1.1 API (`http://127.0.0.1:8085/v1`)

| 항목 | 값 |
|---|---|
| Base URL | `http://127.0.0.1:8085/v1` |
| 모델 ID | `pickle2api` 또는 `picklimation` |
| 인증 키 파일 | `~/.picklimation/owner.key` (`0600`) |
| Chat Completions | `POST /v1/chat/completions` (`stream=true`, `--keyless-chat`) |
| Responses API | `POST /v1/responses`, `GET /v1/responses/{id}`, `POST .../cancel` |
| 준비 상태 | `GET /v1/readiness` (`python3 -B pickle2api.py status`) |
| 디바이스/브라우저 조회 | `GET /v1/device/status`, `GET /v1/device/observe`, `POST /v1/device/control` |
| 작업 폴더 조작 | `POST /v1/workspace/{action}` |

### 다중 계정 풀 & 헤더 지정
```sh
python3 -B pickle2api.py account-add --account work --aside-profile <SECOND_UUID>
python3 -B pickle2api.py serve --account-cap 5 --dispatch-cap 10
```
- `X-Worker-Account: work` 헤더 또는 `POST /v1/jobs`의 `"account": "work"` 필드로 특정 계정 지정 가능
- `python3 -B pickle2api.py manage` 메뉴에서 계정별 5시간 할당량 및 일시정지/재개 제어 가능

---

## 5. 로컬 & 원격 MCP 조작 (`client.py mcp`)

```sh
python3 -B config.py omp
```
출력된 JSON을 OMP / MCP 클라이언트 설정에 추가하면 아래 도구를 바로 사용할 수 있습니다.

- **작업 큐 제어**: `picklimation_submit`, `picklimation_get`, `picklimation_cancel`, `picklimation_runs`, `picklimation_accounts`, `picklimation_quota`
- **디바이스·웹 브라우저 관찰 및 안전 조작**:
  - `pickle_device_status`: 현재 앱/웹 세션 준비 여부 및 승인 게이트 검사
  - `pickle_device_observe`: 현재 화면 텍스트·입력창·버튼 관찰(신뢰되지 않은 데이터로 격리)
  - `pickle_device_control`: 안전한 UI 내비게이션만 허용 (`open_app`, `refresh`, `scroll_up`, `scroll_down`)
  - `pickle_device_send`: 영속 큐를 통한 단일 전송 및 대기
- **프로젝트 작업 폴더 도구 (`--workspace` 활성화 시)**: `pickle_workspace_list`, `pickle_workspace_read`, `pickle_workspace_search`, `pickle_workspace_write`, `pickle_workspace_edit`, `pickle_workspace_exec`

---

## 6. 안전 보장 및 성능 아키텍처

1. **결제·예약·해지·통화 자동 클릭 전면 차단 (`action_approval_required`)**
   - `device_bridge.py`와 `browser_bridge.py`가 공통 `classify_texts` 정책을 적용해 결제/예약/예매/구독 해지/통화 승인 화면이 감지되면 즉시 작업을 멈추고 사용자 확인을 요청합니다.
2. **중복 전송 방지 (`uncertain` 홀드 + `receipt.json`)**
   - 전송 도중 연결이 끊기거나 타임아웃되면 원자적(`0600`) 영수증과 원장 상태를 대조해 자동으로 재전송하지 않고 계정/라우트를 안전하게 보류합니다.
3. **고성능 저지연 엔진**
   - **SQLite WAL + `busy_timeout=5000`**: 읽기·쓰기 경합을 최소화합니다.
   - **HTTP/1.1 Keep-Alive**: 소유자/워커 리스너 모두 연결 재사용과 안전 상태 리셋을 지원합니다.
   - **즉시 기상(`Condition` + `reserve?wait=25`)**: 신규 작업 등록 또는 일시정지 해제 시 폴링 대기 없이 즉시 깨어납니다.

---

## 7. 진단, 오프라인 검증 및 결정적 릴리즈 빌드

```sh
# 환경 점검
python3 -B pickle2api.py doctor

# 오프라인 전체 테스트 스위트 실행
python3 -B -m unittest discover -s tests -v

# OpenAPI 명세 재생성
python3 -B config.py connector connector.example.com > connector.openapi.json

# 재현 가능한 릴리즈 아카이브 및 SHA256SUMS 생성
python3 -B tools/build_release.py --output /tmp/picklimation-dist
```
