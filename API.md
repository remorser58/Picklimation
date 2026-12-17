# Pickle2api API (`v0.3.0`)

Check `GET /v1/readiness` before creating a turn. A blocked device can return HTTP 503 without queuing a new job. An identical keyed replay can still retrieve a previous job. A connector reports readiness for 60 seconds after worker activity.

A device reply requires the original message history followed by the exact outgoing user text and one assistant message. A DroidPod `screen_read` response must supply ordered `messages` with `role` and `text` or `content`. The new assistant message needs its own completion signal. DroidPod can supply `status: completed` or `complete: true`. Native bridges require a completion label on that answer. A progress bar disappearing or a pause in streaming cannot establish completion. A text-only notification or a reply with no matching question cannot complete a job. If the result is `uncertain`, inspect the original conversation before resuming. Do not submit it under another key.

Use base URL `http://127.0.0.1:8085/v1`, owner key `~/.picklimation/owner.key`, and model `pickle2api` (or canonical `picklimation`). Both HTTP listeners speak **HTTP/1.1 keep-alive** and return `X-Should-Retry: false` on errors and `202` pending results.

## Owner Endpoints (`8085`)

| Method | Path | Contract |
| --- | --- | --- |
| GET | `/v1/models` | Product aliases (`pickle2api`) and canonical `picklimation` model |
| GET | `/v1/models/{id}` | Single model metadata (`pickle2api` or `picklimation`) |
| GET | `/v1/health` | Authenticated process health and version |
| GET | `/v1/readiness` | `200` when ready, `503` when blocked (`device_accounts` or connector worker status) |
| GET | `/v1/capabilities` | Transport binding, limits, local MCP, browser session, and Responses features |
| GET | `/v1/accounts` | Worker/device/browser account dispatch counts, in-flight jobs, and holds |
| GET | `/v1/quota` | Aggregate 5-hour cap and hold status for `picklimation` |
| POST | `/v1/jobs` | Queue durable job with `Idempotency-Key` |
| GET | `/v1/jobs/{id}?wait=20` | Long-poll durable job status and result (`0..25` seconds) |
| POST | `/v1/jobs/{id}/cancel` | Cancel unfinished job (`running` cancels trigger `uncertain` hold) |
| GET | `/v1/jobs/{id}/runs?after=0` | Paginated command audit log for exec-enabled jobs |
| POST | `/v1/accounts/{name}/pause\|resume` | Per-account hold control (`unknown_account` on missing alias) |
| POST | `/v1/quota/picklimation/pause\|resume` | Route-level hold control (`manual`, `uncertain` recovery) |
| POST | `/v1/chat/completions` | OpenAI-compatible text Chat Completions (`--keyless-chat`, `stream=true`, `X-Worker-Account`) |
| POST | `/v1/responses` | OpenAI Responses create (`background=true`, `stream=true`, `X-Worker-Account`) |
| GET | `/v1/responses/{resp_id}` | Retrieve Responses snapshot |
| POST | `/v1/responses/{resp_id}/cancel` | Cancel background Response |
| GET | `/v1/device/status` | Live macOS, Android, Aside, or Chrome CDP readiness and approval gate check |
| GET | `/v1/device/observe` | Current visible UI texts, composer state, and buttons (optional `?account=`) |
| POST | `/v1/device/control` | Safe UI navigation (`open_app`, `refresh`, `scroll_up`, `scroll_down`) |
| POST | `/v1/workspace/{action}` | Bounded local workspace operations when `--workspace` is active |

## Connector Endpoints (`8086`)

- `POST /mcp`: JSON-RPC (`2025-11-25`, `2025-06-18`, `2025-03-26`, `2024-11-05`) exposing `reserve` (supports optional `wait: 0..25` seconds for instant wakeup), `receive`, `report`, optional `skill_read`, and scoped `workspace_*` tools.
- `POST /work/{action}`: REST mirror of connector tools with worker Bearer authentication.

## Client Examples

```sh
KEY=$(cat ~/.picklimation/owner.key)
curl -sS http://127.0.0.1:8085/v1/chat/completions \
  -H "Authorization: Bearer $KEY" \
  -H "Content-Type: application/json" \
  -d '{"model":"pickle2api","messages":[{"role":"user","content":"오늘 일정 요약해 줘"}]}'
```

## Service proxy on the owner port

- `GET /v1/pickle/services` lists request schemas, required fields and reusable actions. `GET /v1/pickle/{service}` describes one service.
- `POST /v1/pickle/{service}` requires the owner token and an `Idempotency-Key`. Example body for `booking` is `{"action":"search","place":"서울역 한식"}`. Use `batch` with an `items` array of one to eight related queries on a single account. A batch shares one Pickle conversation turn.
- `GET /v1/pickle/{service}/{id}?wait=25` retrieves the result. HTTP wait is 0–25 seconds. With `service-get`, use `--contains` to filter locally or `--index` for a one-based batch index. Treat partial results and missing entries as unverified. Availability, prices and payment totals are reported by Pickle.
- `delivery` is submitted, joined, cached, replay or retrieved. Public reads can share pending work. Set `max_age` to 1–300 seconds to reuse recent public results within the same process, account, transport and scope. Private reads and time-sensitive availability require a fresh key for a new lookup. A repeated key with changed arguments returns 409.
- `POST /mcp` on 8085 serves only the lead catalog with a separate `lead.key`. Use `pickle2api.py lead` for stdio. Lead reads wait up to 45 seconds by default (maximum 120). Pass pending `next` to `pickle_proxy_get`. Leads share the default account and can read sensitive information. Keep owner, lead and worker credentials separate. The connector endpoint on 8086 still serves workers.
