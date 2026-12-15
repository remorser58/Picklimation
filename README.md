# Picklimation · Pickle2api (피클동화 · 피클쫀쿠)

**English** | [한국어](docs/i18n/README.ko.md) | [日本語](docs/i18n/README.ja.md) | [简体中文](docs/i18n/README.zh-CN.md)

**Picklimation (Pickle2api · 피클동화 · 피클쫀쿠)** exposes [Pickle (`pickle.com`, `com.pickle.client`)](https://www.pickle.com/) as a **local OpenAI-compatible HTTP/1.1 API (`/v1/chat/completions`, `/v1/responses`)** and a **local/remote MCP gateway** — powered purely by Python 3.10+ standard library with zero third-party runtime dependencies.

Supported local & browser backends:
- **macOS Desktop App (`--backend macos`)**: Accessibility (`osascript` JXA via stdin) bridge for `/Applications/Pickle.app`.
- **Android / DroidPod (`--backend droid`)**: Local `adb` UIAutomator or remote authenticated [DroidPod](https://github.com/remorser58/droidpod) MCP over HTTPS/loopback HTTP.
- **Aside Browser Session (`--backend aside`)**: Sends through an already signed-in Aside Browser profile (`aside mcp --profile <uuid>`) without importing cookies or starting a separate browser window.
- **Chrome DevTools Protocol (`--backend cdp`)**: Connects to an already signed-in Chromium/Google Chrome session on `127.0.0.1:<cdp-port>` via pure-stdlib RFC 6455 loopback WebSocket (`Runtime.evaluate`).
- **Remote Connector / MCP Worker (`--backend connector`)**: Long-polling (`/work/reserve?wait=...`) HTTP & MCP worker queue with bounded local workspace manipulation & `sandbox-exec` isolation.

Related sibling projects:
- [Bot Hub (`bothub`)](https://github.com/remorser58/bothub): Unified local orchestrator and shared agent threads across providers and external bots.
- [Keyrimation · Keyring2api (키링동화)](https://github.com/remorser58/Keyrimation): Keyring (`com.ilevit.pmf.pepper`) local API & MCP bridge.
- [Musemation · Muse2api (뮺동화)](https://github.com/remorser58/Musemation): Meta Muse local API & MCP bridge.
- [Duetomation · Duet2api (듓동화)](https://github.com/remorser58/Duetomation): Claude Duet local API & MCP bridge.

## Interactive Start

```sh
python3 -B pickle2api.py
```

Running without arguments in an interactive terminal launches guided discovery across installed `Pickle.app`, Aside Browser profiles, loopback Chrome CDP debugging ports, and connected ADB Android devices, lets you resolve occupied TCP ports (`select_ports`), saves `api-product.json` (`0600`), and starts both HTTP/1.1 keep-alive listeners (`8085` owner, `8086` connector).

Non-interactive setup examples:

```sh
# 1) macOS Pickle.app Accessibility bridge + local workspace MCP
python3 -B pickle2api.py setup --backend macos --workspace /abs/path/to/project --allow-write
python3 -B pickle2api.py serve

# 2) Already signed-in Aside Browser profile (`aside host profiles --json`)
python3 -B pickle2api.py setup --backend aside --aside-profile 00000000-0000-4000-8000-000000000001
python3 -B pickle2api.py serve

# 3) Chrome CDP debugging port on loopback (`--remote-debugging-port=9222`)
python3 -B pickle2api.py setup --backend cdp --cdp-port 9222 --chrome-profile "Profile 1"
python3 -B pickle2api.py serve

# 4) Android (ADB or DroidPod Remote MCP)
python3 -B pickle2api.py setup --backend droid --droidpod-url https://phone.example.com/mcp --droidpod-key-file ~/.picklimation/droidpod.key
python3 -B pickle2api.py serve

# 5) Connector / Remote Worker mode (macOS & Linux)
python3 -B pickle2api.py setup --backend connector --workspace /abs/path/to/project --allow-write --allow-exec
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

Add secondary accounts while keeping credentials private inside `~/.picklimation`:

```sh
python3 -B pickle2api.py account-add --account team-a --aside-profile 00000000-0000-4000-8000-000000000002
python3 -B pickle2api.py account-add --account work --droidpod-url https://phone-2.example.com/mcp --droidpod-key-file ~/.picklimation/work.key
python3 -B pickle2api.py serve --account-cap 5 --dispatch-cap 10
```

Pin a request to a specific pool member with `X-Worker-Account: team-a` on `/v1/chat/completions` or `/v1/responses`, or `{"account": "team-a"}` on `POST /v1/jobs`.

## Local MCP Manipulation (`python3 -B client.py mcp`)

Generate the MCP config snippet with `python3 -B config.py omp`:
- **Queue tools**: `picklimation_submit`, `picklimation_get`, `picklimation_cancel`, `picklimation_runs`, `picklimation_accounts`, `picklimation_quota`
- **Device & Web inspection / safe control**: `pickle_device_status`, `pickle_device_observe`, `pickle_device_control`, `pickle_device_send`
- **Bounded workspace tools** (when `--workspace` is enabled): `pickle_workspace_list`, `pickle_workspace_read`, `pickle_workspace_search`, `pickle_workspace_write`, `pickle_workspace_edit`, `pickle_workspace_exec`

## Safety Guarantees

- **Human approval gate (`action_approval_required`)**: Picklimation inspects desktop, Android, and Web UI text/buttons before and during every turn and **never** clicks payment, order, booking, subscription-cancellation, or phone-call confirmations.
- **No automatic retry (`uncertain`)**: Interrupted, timed-out, or ambiguous UI dispatches record a durable single-send `receipt.json` and place the route/account on hold rather than risking duplicate prompts.
- **Loopback isolation**: Owner (`8085`) and Connector (`8086`) listeners enforce separate `0600` keys, reject browser `Origin` headers, validate `Host`, and store all SQLite ledgers in private `0700` directories with WAL mode.

## Offline Verification & Release Build

```sh
python3 -B -m unittest discover -s tests -v
python3 -B config.py connector connector.example.com > connector.openapi.json
python3 -B tools/build_release.py --output /tmp/picklimation-dist
```

## CLI (`pickle2cli.py`, 2cli)

Agent-native CLI wrapper around the local `pickle2api` / `server.py` owner API with piped stdin, `-f <file>` context, interactive REPL (`/observe`, `/device`, `/control`), and semantic exit codes (`0` OK, `1` error, `2` usage, `3` auth, `4` quota, `5` `action_approval_required`) — see [SKILL.md](docs/skills/pickle-cli/SKILL.md).

```sh
python3 -B pickle2cli.py install-cli --json    # Install ~/.local/bin/pickle
pickle status --json
pickle observe --json
pickle ask --json "Summarize recent activity"
git diff | pickle ask -f README.md --json "Review this change"
```
