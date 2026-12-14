# Pickle2api Operations (`v0.2.0`)

## Quick Start by Backend

1. **Install Python 3.10+** on macOS or Linux.
2. **macOS Desktop (`macos`)**: Install [Pickle.app](https://www.pickle.com/download/mac), run `python3 -B pickle2api.py setup --backend macos`, and grant Accessibility + System Events permission in System Settings > Privacy & Security when prompted.
3. **Aside Browser (`aside`)**: Open Aside Browser with your Pickle account signed in, list profiles via `aside host profiles --json`, then run `python3 -B pickle2api.py setup --backend aside --aside-profile <UUID>`.
4. **Chrome DevTools (`cdp`)**: Launch Chrome/Chromium with `--remote-debugging-port=9222` on loopback (`127.0.0.1`), sign in at `https://www.pickle.com/`, and run `python3 -B pickle2api.py setup --backend cdp --cdp-port 9222`.
5. **Android (`droid`)**: Enable USB debugging for `adb` (`--adb-serial SERIAL`) or configure [DroidPod](https://github.com/remorser58/droidpod) (`--droidpod-url URL --droidpod-key-file ~/.picklimation/droidpod.key`).
6. **Connector (`connector`)**: Run `python3 -B pickle2api.py setup --backend connector --workspace /abs/project --allow-write`.
7. Start the service: `python3 -B pickle2api.py serve`.

## Health Checks & Diagnostics

- Offline environment verification: `python3 -B pickle2api.py doctor`
- Live readiness probe: `python3 -B pickle2api.py status`
- Interactive account holds & 5-hour quota inspection: `python3 -B pickle2api.py manage`

## Restart, Recovery & Safety Gates

- **Uncertain Hold**: If the server or browser/device bridge terminates while a turn is `running`, restarting automatically marks that turn `uncertain` and pauses the route or affected account (`recover_device`). Verify the UI state in Pickle directly before running `python3 -B client.py resume` or `client.py account-resume <name>`.
- **Approval Gate (`action_approval_required`)**: Payment confirmations, reservation locks, subscription cancellations, and call approvals halt automation immediately and require direct human confirmation inside the Pickle UI.
- **SQLite WAL & Instance Lock**: `server.lock` prevents two server instances from opening the same `--home` directory concurrently. Backups should only be taken while stopped (`jobs.sqlite3`, `owner.key`, `api-product.json`).
