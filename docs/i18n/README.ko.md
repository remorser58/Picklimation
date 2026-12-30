# Picklimation · Pickle2api (핔동화 · 핔쫀쿠)

[English](../../README.md) · **한국어** | [日本語](README.ja.md) | [简体中文](README.zh-CN.md)

**핔동화(Picklimation)**는 [피클(Pickle)](https://www.pickle.com/)을 로컬 OpenAI 호환 API와 MCP 서버로 연결합니다. [pickle2cli.py](../skills/pickle-cli/SKILL.md)로 터미널에서 질문하거나 파일과 표준 입력을 함께 보낼 수 있습니다. Windows, macOS, Linux에서 Python 3.10 이상으로 실행하며 외부 Python 패키지가 필요 없습니다. Windows PowerShell에서는 `python3` 대신 `python`을 사용하세요. [Windows 설치 안내](../../README.md#windows-quick-start)를 참고하세요. Windows에서는 아래의 0600 파일 권한 대신 비공개 접근 제어 목록을 사용합니다. 앱 제어, iPhone 미러링과 작업 폴더 명령 실행은 macOS 전용입니다.

이 프로젝트는 [MIT 라이선스](../../LICENSE)로 배포됩니다. 관련 형제 저장소:
- [Bot Hub (`bothub`)](https://github.com/remorser58/bothub): 여러 2API 제공자와 봇을 하나의 로컬 작업 큐 및 공유 스레드로 통합하는 오케스트레이터
- [Keyrimation · Keyring2api (킬동화)](https://github.com/remorser58/Keyrimation): 키링(`com.ilevit.pmf.pepper`) 로컬 API 및 MCP 브릿지
- [Musemation · Muse2api (뮺동화)](https://github.com/remorser58/Musemation): Meta Muse 로컬 API 및 MCP 브릿지
- [Duetomation · Duet2api (듓동화)](https://github.com/remorser58/Duetomation): Claude Duet 로컬 API 및 MCP 브릿지

---

## 피클 서비스 프록시

Mac에서는 iPhone 미러링을 열고 피클의 대화 화면을 맨 앞으로 옮기세요. `python3 -B pickle2api.py setup --backend mirroring`으로 설정하고 `python3 -B pickle2api.py inspect`로 전송 없이 화면 인식 상태를 확인합니다. 미러링은 실험 기능입니다. 준비 상태만으로 답변 수신이나 개별 서비스의 계정 연결을 보장할 수 없습니다.

자동 입력이 어려우면 서버를 멈추고 `python3 -B pickle2api.py setup --backend connector`를 사용하세요. 두 방식 모두 `python3 -B pickle2api.py serve`로 서버를 시작합니다. 수동 전달 시에는 별도 터미널에서 `python3 -B pickle2api.py relay`를 실행하고 요청을 검토해 피클에 전달하세요. 답변을 붙여넣고 새 줄에 `/done`을 입력해 확인하면 한 건이 끝납니다.

[피클의 연결 서비스](https://play.google.com/store/apps/details?id=com.pickle.client&hl=ko)에 대한 조회·요약·초안 요청입니다. 목록은 요청 형식이며 계정별 권한과 결과는 앱에서 확인하세요. 결제, 예약 확정, 통화, 메시지 발송은 직접 승인해야 합니다. 아래 마지막 명령의 `$ID`는 묶음 요청에서 반환된 작업 ID입니다.

~~~sh
python3 -B pickle2cli.py services
python3 -B pickle2cli.py booking search '성수역 한식' --key dinner-01
python3 -B pickle2cli.py service calls draft '통신사 요금제 변경 문의'
python3 -B pickle2cli.py service gmail summary '이번 주 회의'
python3 -B pickle2cli.py batch '[{"service":"map","action":"route","origin":"서울역","query":"강남역"},{"service":"booking","action":"search","place":"강남역 한식"}]'
python3 -B pickle2cli.py service-get batch "$ID" --index 1
~~~

`python3 -B config.py lead`가 서비스 전용 MCP 설정을 출력합니다. `pickle_ready`로 기본 계정을 확인하고 `pickle_proxy_services`에서 필드를 조회하세요. `pickle_proxy_booking` 등에서 대기 시간이 지나면 `next`를 그대로 `pickle_proxy_get`에 넘기면 됩니다. HTTP 클라이언트는 `http://127.0.0.1:8085/mcp`와 `~/.picklimation/lead.key`를 사용합니다. 리드끼리는 기본 계정의 결과를 공유합니다. 기기 조작·작업공간 접근은 소유자 전용입니다.

서버는 선택 기능인 대화 기록기를 꺼도 개인 작업 원장에 요청과 답변을 저장합니다. Windows에서 기록기를 쓰려면 Bun을 PATH에 추가하고 저장소의 `omation-memory.ts`를 `$HOME\.local\bin\omation-memory.ts`로 복사하세요. 기본 기록 대상은 OMP입니다. `bun "$HOME\.local\bin\omation-memory.ts" --status`로 저장 대상을 확인하고 로컬 기록만 원하면 `--status` 대신 `--setup local`을 사용하세요.

`OMATION_MEMORY_WRITER`를 지정하지 않으면 서버가 시작할 때 이 폴더에서 설치된 기록기를 찾습니다. 같은 이름의 `.exe`가 있으면 먼저 사용합니다. 특정 기록기를 쓰려면 `OMATION_MEMORY_WRITER`에 절대 경로를 설정하세요. macOS와 Linux에서는 `~/.local/bin/omation-memory`를 자동으로 찾습니다. 추가 기록을 막으려면 서버 시작 전에 PowerShell에서 `$env:OMATION_MEMORY_WRITER = 'off'`, macOS나 Linux에서 `export OMATION_MEMORY_WRITER=off`를 설정하세요.

## 1. 연결 방식과 준비 조건

로컬 ADB를 쓰려면 `adb devices`에서 기기 번호를 확인하고 해당 기기에서 ADB Keyboard(`com.android.adbkeyboard/.AdbIME`)를 선택하세요. 입력 원문을 확인할 수 없으면 전송하지 않습니다. 키보드를 사용할 수 없으면 DroidPod를 선택하세요.

기기 화면에서 채팅 입력창을 식별할 수 있어야 합니다. 문의·검색 양식이나 전송 버튼만 있는 화면에서는 원문을 입력하지 않습니다. `device_composer_unavailable`이 표시되면 해당 앱의 채팅 화면을 전면에 열고 `status`를 다시 확인하세요.

웹 연결은 실험 기능입니다. 공개 홈페이지에는 채팅 입력창이 없습니다. 작성자와 생성 상태를 구분할 수 있는 실제 대화 주소가 있을 때만 `--url`로 지정하세요. CDP는 포트별로 연결하므로 계정마다 별도 포트가 필요합니다.

서버를 실행한 뒤 다른 터미널에서 `python3 -B pickle2api.py status`를 실행하세요. `ready`가 거짓이면 `hint`를 확인하세요. 커넥터는 최근 60초 안에 작업자가 접속해야 준비 상태가 됩니다. `uncertain`이면 앱에서 직전 요청을 확인한 뒤 재개하세요.

| 백엔드 (`--backend`) | 대상 환경 | 전달 방식 | 특징 |
|---|---|---|---|
| `macos` | macOS `Pickle.app` (`com.pickle.client`) | `osascript` JXA stdin 파이프 (Accessibility) | 명령 인자(argv)로 프롬프트를 노출하지 않음 |
| `aside` | Aside Browser (`pickle.com`) | `aside mcp --profile <UUID>` stdio JSON-RPC | 이미 로그인한 Aside 프로필에 전용 탭 1개만 연결 |
| `cdp` | Chrome / Chromium (`pickle.com`) | `127.0.0.1:<cdp-port>` HTTP + RFC 6455 WebSocket | 이미 열린 Chrome 디버깅 세션 직접 제어 |
| `droid` | Android `com.pickle.client` | 로컬 `adb` UIAutomator 또는 원격 DroidPod MCP | USB 디버깅 및 폰 원격 제어 모두 지원 |
| `connector` | 원격 워커 / OMP / CLI | HTTP/1.1 & MCP 장기 폴링 (`wait=0..25`) | `--workspace` 파일 편집 및 `sandbox-exec` 지원 |

---

## 2. 터미널에서 바로 시작하기 (대화형 마법사)

처음 실행하면 설치된 앱과 연결된 Android 기기를 확인하고 커넥터를 포함한 선택지를 보여 줍니다. 웹 연결은 대화 주소를 지정했을 때만 메뉴에 나타납니다.

```sh
python3 -B pickle2api.py
```

- 기본 포트(`8085` 소유자 API, `8086` 커넥터)가 이미 사용 중이면 빈 포트를 자동으로 찾아 변경·저장할 수 있습니다.
- 설정이 완료되면 `~/.picklimation/api-product.json`(Windows 개인 ACL, macOS·Linux `0600`)과 `~/.picklimation/jobs.sqlite3`(SQLite WAL)이 생성되고 서버가 시작됩니다.
- 별도 상태 폴더가 필요하면 `--home ~/.picklimation-work` 옵션을 모든 명령에 함께 전달하세요.

---

## 3. 자동화 / 비대화형 CLI 설정 (`setup` + `serve`)

### A. macOS `Pickle.app` 데스크톱 제어
```sh
python3 -B pickle2api.py setup --backend macos
python3 -B pickle2api.py serve
```
처음 제어 시 `시스템 설정 > 개인정보 보호 및 보안 > 손쉬운 사용 / 자동화`에서 터미널 권한을 허용하세요.

### B. 이미 로그인된 Aside Browser 프로필 연결 (`--backend aside`)
```sh
aside host profiles --json
python3 -B pickle2api.py setup --backend aside --aside-profile "$ASIDE_UUID" --url "$CHAT_URL"
python3 -B pickle2api.py serve
```
- 다른 탭의 주소·쿠키·저장된 비밀번호는 절대 읽지 않으며, 전용 탭 1개만 열어 종료 시 자동으로 닫습니다.
- 전송 전에 잘못 열린 탭이나 미완성 초안을 확인하세요.

### C. Google Chrome CDP 웹 연결 (`--backend cdp`)
```sh
# 예: Chrome 디버깅 포트 실행 후
python3 -B pickle2api.py setup --backend cdp --cdp-port 9222 --url "$CHAT_URL"
python3 -B pickle2api.py serve
```
- `127.0.0.1` 루프백 CDP 주소만 허용하며 외부 웹소켓 호스트는 차단합니다.

### D. Android (`adb` 또는 원격 DroidPod MCP)
```sh
# 로컬 USB ADB
python3 -B pickle2api.py setup --backend droid --adb-serial "$DEVICE_SERIAL"
python3 -B pickle2api.py serve

# 원격 DroidPod MCP (HTTPS + 사용자 전용 폴더와 키 파일)
python3 -B pickle2api.py setup --backend droid \
  --droidpod-url https://phone.example.com/mcp \
  --droidpod-key-file ~/.picklimation/droidpod.key
python3 -B pickle2api.py serve
```

### E. 원격 커넥터 / 워커 풀 모드 (`--backend connector`)
```sh
python3 -B pickle2api.py setup --backend connector
python3 -B pickle2api.py serve
```

---

## 4. OpenAI 호환 HTTP/1.1 API (`http://127.0.0.1:8085/v1`)

| 항목 | 값 |
|---|---|
| Base URL | `http://127.0.0.1:8085/v1` |
| 모델 ID | `pickle2api` 또는 `picklimation` |
| 인증 키 파일 | `~/.picklimation/owner.key` (Windows 개인 ACL, macOS·Linux `0600`) |
| Chat Completions | `POST /v1/chat/completions` (`stream=true`, `--keyless-chat`) |
| Responses API | `POST /v1/responses`, `GET /v1/responses/{id}`, `POST .../cancel` |
| 준비 상태 | `GET /v1/readiness` (`python3 -B pickle2api.py status`) |
| 디바이스/브라우저 조회 | `GET /v1/device/status`, `GET /v1/device/observe`, `POST /v1/device/control` |
| 작업 폴더 조작 | `POST /v1/workspace/{action}` |

### 다중 계정 풀 & 헤더 지정

서버를 중지한 뒤 현재 연결 방식에 맞는 명령 하나를 선택하세요. 동일한 기기나 프로필을 계정 두 개에 등록할 수 없습니다.
```sh
# Aside로 설정한 경우에만 실행
python3 -B pickle2api.py account-add --account work --aside-profile "$SECOND_UUID"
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
   - 전송 도중 연결이 끊기거나 타임아웃되면 비공개 영수증과 원장 상태를 대조해 자동으로 재전송하지 않고 계정/라우트를 안전하게 보류합니다.
3. **고성능 저지연 엔진**
   - **SQLite WAL + `busy_timeout=5000`**: 읽기·쓰기 경합을 최소화합니다.
   - **HTTP/1.1 Keep-Alive**: 소유자/워커 리스너 모두 연결 재사용과 안전 상태 리셋을 지원합니다.
- SQLite WAL과 HTTP/1.1 연결 재사용을 지원합니다.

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
