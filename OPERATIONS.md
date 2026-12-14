# Pickle2api operations

## Quick start

1. Install Python 3.10+ on macOS or Linux.
2. On macOS with Pickle desktop installed (`https://www.pickle.com/download/mac`), run `python3 pickle2api.py setup --backend macos` and grant Accessibility permission if prompted.
3. On Android via local `adb` or remote `DroidPod` MCP (`com.pickle.client`), run `python3 pickle2api.py setup --backend droid --adb-serial SERIAL` or pass `--droidpod-url` and `--droidpod-key-file`.
4. For Connector / Remote MCP workers (Linux or macOS), run `python3 pickle2api.py setup --backend connector`.
5. Add `--workspace /absolute/path/to/project` (and `--allow-write` if desired) so local MCP clients (`python3 client.py mcp`) can also manipulate local project files alongside Pickle.
6. Run `python3 pickle2api.py serve` to start owner port `8085` and connector port `8086`.

## Safety gates

- Any UI confirmation dialog for payment, order, booking or phone call triggers `action_approval_required`; the owner must inspect and confirm directly inside the Pickle app.
- Interrupted or timed-out turns never retry automatically (`uncertain` holds the account/route until verified).
