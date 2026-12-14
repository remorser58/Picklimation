"""One non-retrying browser worker per account over the shared job ledger."""
import hashlib
import json

from device_queue import DeviceRunner
from ledger import DEFAULT_ACCOUNT


def binding(bridge, provider, url=None):
    """Stable digest identifying the browser session binding for one bridge."""
    attached = getattr(bridge, "attached", None)
    if attached:
        value = [provider, *attached, url or getattr(bridge, "url", "") or ""]
    else:
        profile = getattr(bridge, "profile_path", None)
        info = profile.stat()
        value = [provider, str(profile.resolve()), info.st_dev, info.st_ino, url or ""]
    return hashlib.sha256(json.dumps(value, separators=(",", ":")).encode()).hexdigest()


class BrowserRunner(DeviceRunner):
    """Non-retrying Web/Browser worker sharing the instant-wakeup DeviceRunner loop."""

    def __init__(self, db, bridge, activity=None, account=DEFAULT_ACCOUNT):
        super().__init__(db, bridge, activity=activity, account=account)
        self.profile_identity = binding(bridge, self.provider)
        with self._lock:
            self._state["code"] = "browser_starting"
            self._state["transport"] = bridge.target.transport

    def _set(self, state):
        super()._set({
            **state,
            "code": "browser_provider_busy" if state.get("code") == "device_provider_busy" else state.get("code"),
        })
