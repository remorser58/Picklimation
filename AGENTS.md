# Picklimation maintainers

- Python 3.10+ standard library on Linux or macOS. Run from this repository root.
- Run `python3 -B -m unittest discover -s tests -v` for the offline suite. Keep live Pickle credentials, installs and network calls out of tests.
- `server.py` isolates the owner (`8085`) and worker/connector (`8086`) HTTP listeners. `ledger.py` holds the durable queue (`user_version` 2/3), account pools, leases and command audit logs.
- `device_bridge.py` drives `Pickle.app` on macOS (`osascript` JXA Accessibility via stdin) or Android `com.pickle.client` (`adb` or remote `DroidPod` MCP), never auto-approving payments, orders, bookings or calls (`action_approval_required`).
- `local_mcp.py` and `client.py` expose owner queue, local device observation/control and workspace tools over stdio MCP.
- Route only to `picklimation` (`pickle2api`). No automatic retry or fallback.
- Every error code passed to `require`, `Problem`, or `valid_text` must name a remediation hint in `HINTS` in `server.py`.
- `chat.py` must stay identical to the shared sibling copy apart from its `ledger` import line.
- Regenerate `connector.openapi.json` with `python3 -B config.py connector connector.example.com > connector.openapi.json`. Never commit keys, receipts or private home state.
