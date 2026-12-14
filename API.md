# Pickle2api API

Use base URL `http://127.0.0.1:8085/v1`, owner key `~/.picklimation/owner.key`, and model `pickle2api` (or canonical `picklimation`).

## Endpoints

| Method | Path | Contract |
| --- | --- | --- |
| GET | `/v1/models` | Product aliases and canonical `picklimation` model |
| GET | `/v1/health` | Authenticated process health |
| GET | `/v1/readiness` | `200` when ready, `503` when blocked (`device_accounts` or connector worker status) |
| GET | `/v1/capabilities` | Transport binding, limits, local MCP and Responses features |
| GET | `/v1/accounts` | Worker/device account dispatch counts and holds |
| POST | `/v1/jobs` | Queue durable job with `Idempotency-Key` |
| GET | `/v1/jobs/{id}?wait=20` | Poll durable job status and result |
| POST | `/v1/jobs/{id}/cancel` | Cancel unfinished job |
| POST | `/v1/chat/completions` | OpenAI-compatible text Chat Completions (supports `--keyless-chat`, `stream=true`) |
| POST | `/v1/responses` | OpenAI Responses create (`background=true`, `stream=true`) |
| GET | `/v1/responses/{resp_id}` | Retrieve Responses snapshot |
| POST | `/v1/responses/{resp_id}/cancel` | Cancel background Response |
| GET | `/v1/device/status` | Live macOS/Android Pickle app readiness and approval gate check |
| GET | `/v1/device/observe` | Current visible UI texts, composer state and buttons |
| POST | `/v1/device/control` | Safe UI navigation (`open_app`, `refresh`, `scroll_up`, `scroll_down`) |
| POST | `/v1/workspace/{action}` | Bounded local workspace operations when `--workspace` is active |
