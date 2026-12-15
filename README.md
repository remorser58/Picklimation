# Picklimation · Pickle2api (핔동화 · 핔쫀쿠)

**English** | [한국어](docs/i18n/README.ko.md) | [日本語](docs/i18n/README.ja.md) | [简体中文](docs/i18n/README.zh-CN.md)

<p align="center">
  <a href="https://www.pickle.com/"><img src="pickle.webp" alt="Pickle mascot at a desk with a laptop and phone" width="80%"></a>
</p>

**Picklimation (핔동화)** connects [Pickle](https://www.pickle.com/) to a local OpenAI-compatible API for Chat Completions and Responses, a Python CLI and an MCP server. Use [pickle2cli.py](docs/skills/pickle-cli/SKILL.md) to submit prompts, pipe text and attach files. Requires Python 3.10+ on macOS or Linux.

**핔동화(Picklimation)**는 [피클(Pickle)](https://www.pickle.com/)을 로컬 OpenAI 호환 API와 MCP 서버로 연결합니다. [pickle2cli.py](docs/skills/pickle-cli/SKILL.md)로 터미널에서 질문하거나 파일과 표준 입력을 함께 보낼 수 있습니다. macOS와 Linux에서 Python 3.10 이상으로 실행하며 외부 Python 패키지가 필요 없습니다.

## Connection requirements

For local ADB, select ADB Keyboard (`com.android.adbkeyboard/.AdbIME`) on the intended device. The bridge checks the entered text before sending. Use DroidPod if you cannot enable that keyboard.

Browser modes are experimental. The public homepage is a download page. Use `--url` only with a signed-in chat on the provider’s domain that exposes author roles, a Send button and generation state. Check `status` before sending. CDP selects a debugging port, so use a separate port for each account.

Start the server, then run `python3 -B pickle2api.py status` in a second terminal. If `ready` is false, follow the returned `hint`. A connector needs an active worker polling for jobs.
- **macOS Desktop App (`--backend macos`)**: Accessibility (`osascript` JXA via stdin) bridge for `/Applications/Pickle.app`.
- **Android / DroidPod (`--backend droid`)**: Local `adb` UIAutomator or remote authenticated [DroidPod](https://github.com/remorser58/droidpod) MCP over HTTPS/loopback HTTP.
- **Experimental browser modes**. Use an explicitly selected Aside profile or loopback CDP port with a compatible chat URL.
- **Remote Connector / MCP Worker (`--backend connector`)**: Long-polling (`/work/reserve?wait=...`) HTTP & MCP worker queue with bounded local workspace manipulation & `sandbox-exec` isolation.

Related sibling projects:
- [Bot Hub (`bothub`)](https://github.com/remorser58/bothub): Unified local orchestrator and shared agent threads across providers and external bots.
- [Keyrimation · Keyring2api (킬동화)](https://github.com/remorser58/Keyrimation): Keyring (`com.ilevit.pmf.pepper`) local API & MCP bridge.
- [Musemation · Muse2api (뮺동화)](https://github.com/remorser58/Musemation): Meta Muse local API & MCP bridge.
- [Duetomation · Duet2api (듓동화)](https://github.com/remorser58/Duetomation): Claude Duet local API & MCP bridge.

## Interactive start

```sh
python3 -B pickle2api.py
```

Run without arguments in an interactive terminal to choose an installed app, connected Android device or a connector. Pass a real chat URL to include browser options.

Choose one backend below. Set each environment variable to its real value first. For a connector, start an MCP worker separately.

```sh
# 1) macOS Pickle.app Accessibility bridge
python3 -B pickle2api.py setup --backend macos
python3 -B pickle2api.py serve

# 2) Experimental. Set CHAT_URL to the signed-in chat and ASIDE_UUID to the selected profile.
python3 -B pickle2api.py setup --backend aside --aside-profile "$ASIDE_UUID" --url "$CHAT_URL"
python3 -B pickle2api.py serve

# 3) Chrome CDP debugging port on loopback (`--remote-debugging-port=9222`)
python3 -B pickle2api.py setup --backend cdp --cdp-port 9222 --url "$CHAT_URL"
python3 -B pickle2api.py serve

# 4) Android (ADB or DroidPod Remote MCP)
python3 -B pickle2api.py setup --backend droid --droidpod-url https://phone.example.com/mcp --droidpod-key-file ~/.picklimation/droidpod.key
python3 -B pickle2api.py serve

# 5) Connector / Remote Worker mode (macOS & Linux)
python3 -B pickle2api.py setup --backend connector
python3 -B pickle2api.py serve
```

## Owner HTTP API & OpenAI Clients (`http://127.0.0.1:8085/v1`)

| Setting | Value |
|---|---|
| Base URL | `http://127.0.0.1:8085/v1` |
| Model ID | `pickle2api` or `picklimation` |
| Owner Key | `~/.picklimation/owner.key` (`0600`) |
| Endpoints | `/v1/chat/completions`, `/v1/responses`, `/v1/jobs`, `/v1/accounts`, `/v1/quota`, `/v1/readiness`, `/v1/health`, `/v1/capabilities`, `/v1/device/*`, `/v1/workspace/*` |
| Transport | HTTP/1.1 persistent keep-alive, SQLite WAL + instant condition wakeup |

## Multi-Account Device & Browser Pools

Stop the server and use only the example matching the configured backend. Each account needs a separate target.

```sh
# For an aside backend only
python3 -B pickle2api.py account-add --account team-a --aside-profile 00000000-0000-4000-8000-000000000002
# For a droid backend only
python3 -B pickle2api.py account-add --account work --droidpod-url https://phone-2.example.com/mcp --droidpod-key-file ~/.picklimation/work.key
python3 -B pickle2api.py serve --account-cap 5 --dispatch-cap 10
```

Pin a request to a specific pool member with `X-Worker-Account: team-a` on `/v1/chat/completions` or `/v1/responses`, or `{"account": "team-a"}` on `POST /v1/jobs`.

## Local MCP Manipulation (`python3 -B client.py mcp`)

Generate the MCP config snippet with `python3 -B config.py omp`:
- **Queue tools**: `picklimation_submit`, `picklimation_get`, `picklimation_cancel`, `picklimation_runs`, `picklimation_accounts`, `picklimation_quota`
- **Device & Web inspection / safe control**: `pickle_device_status`, `pickle_device_observe`, `pickle_device_control`, `pickle_device_send`
- **Bounded workspace tools** (when `--workspace` is enabled): `pickle_workspace_list`, `pickle_workspace_read`, `pickle_workspace_search`, `pickle_workspace_write`, `pickle_workspace_edit`, `pickle_workspace_exec`

## Safety and recovery

- **Manual approval**. When the bridge detects a confirmation prompt, inspect it in the app. UI automation cannot verify the provider’s billing or guarantee detection of every prompt.
- **No automatic retry (`uncertain`)**: Interrupted, timed-out, or ambiguous UI dispatches record a durable single-send `receipt.json` and place the route/account on hold rather than risking duplicate prompts.
- **Loopback isolation**: Owner (`8085`) and Connector (`8086`) listeners enforce separate `0600` keys, reject browser `Origin` headers, validate `Host`, and store all SQLite ledgers in private `0700` directories with WAL mode.

## Offline Verification & Release Build

```sh
python3 -B -m unittest discover -s tests -v
python3 -B config.py connector connector.example.com > connector.openapi.json
python3 -B tools/build_release.py --output /tmp/picklimation-dist
```

## CLI (`pickle2cli.py`, 2cli)

Start the Pickle2api server first. The [Pickle CLI guide](docs/skills/pickle-cli/SKILL.md) covers the interactive shell, files, standard input and exit codes. If `pickle` is already installed by another program, use `python3 -B pickle2cli.py` directly or choose a separate directory with `--bin-dir`.

```sh
python3 -B pickle2cli.py install-cli --json    # Install ~/.local/bin/pickle
pickle status --json
pickle observe --json
pickle ask --json "Summarize recent activity"
git diff | pickle ask -f README.md --json "Review this change"
```
