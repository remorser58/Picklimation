# Picklimation maintainers

- Python 3.10+ standard library on Windows, Linux or macOS. Run from this repository root.
- Run `python3 -B -m unittest discover -s tests -v` for the offline suite. Keep live Pickle credentials, installs and network calls out of tests. On Windows use `python` and set `$env:OMATION_MEMORY_WRITER = 'off'`.
- `server.py` isolates the owner (`8085`) and worker/connector (`8086`) HTTP/1.1 keep-alive listeners. `ledger.py` holds the durable WAL queue (`user_version` 2/3), account pools, long-poll arrivals (`wait=0..25`), leases and command audit logs.
- `device_bridge.py` drives `Pickle.app` on macOS (`osascript` JXA Accessibility via stdin) or Android `com.pickle.client` (`adb` or remote `DroidPod` MCP); `browser_bridge.py` drives `pickle.com` via `aside mcp --profile <uuid>` or loopback Chrome CDP WebSocket. Neither bridge auto-approves payments, orders, bookings or calls (`action_approval_required`).
- `local_mcp.py` and `client.py` expose owner queue, local device/browser observation/control and workspace tools over stdio MCP.
- Route only to `picklimation` (`pickle2api`). No automatic retry or fallback.
- Every error code passed to `require`, `Problem`, or `valid_text` must name a remediation hint in `HINTS` in `server.py`.
- `chat.py` must stay identical to the shared sibling copy apart from its `ledger` import line.
- Regenerate `connector.openapi.json` with `python3 -B config.py connector connector.example.com > connector.openapi.json`. Never commit keys, receipts or private home state.
