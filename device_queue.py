"""Non-retrying device worker per account over the shared job ledger."""
import threading
import time

from ledger import DEFAULT_ACCOUNT, MODELS, OUTPUT_BYTES, Problem, valid_text


class DeviceRunner:
    BUSY, IDLE = 0.25, 2.0

    def __init__(self, db, bridge, activity=None, account=DEFAULT_ACCOUNT):
        self.db, self.bridge, self.activity = db, bridge, activity
        self.provider = MODELS[0]
        self.account = account
        self.route = db.routes[self.provider]
        self.stop = threading.Event()
        self._lock = threading.Lock()
        self._state = {"ready": False, "code": "device_starting", "provider": self.provider,
                       "transport": self.bridge.target.transport}
        self._active_cancel = None
        self._reply_seen_at = None
        self._thread = None

    def status(self):
        with self._lock:
            result = dict(self._state)
            result["reply_seen_at"] = self._reply_seen_at
        result["transport"] = self.bridge.target.transport
        return result

    def _set(self, state):
        safe = {k: v for k, v in state.items() if k in (
            "ready", "code", "provider", "transport", "approval_prompt"
        )}
        safe["checked_at"] = int(time.time())
        with self._lock:
            self._state = safe

    def start(self):
        if self._thread is not None:
            raise RuntimeError("Device runner already started")
        self._thread = threading.Thread(target=self._loop, name="2api-device-" + self.account, daemon=True)
        self._thread.start()
        return self

    def _monitor(self, job_id, cancelled, done):
        while not done.wait(0.2):
            try:
                allowed = (not self.stop.is_set() and not self.db.stop.is_set()
                           and self.db.get(job_id)["state"] == "running")
            except Exception:
                allowed = False
            if not allowed:
                cancelled.set()
                return

    def once(self):
        state = self.bridge.status()
        self._set(state)
        if not state.get("ready") or self.stop.is_set() or self.db.stop.is_set():
            return False
        offer = self.db.offer(self.provider, self.route, self.account)
        if not offer["available"]:
            return False
        uid, ticket = offer["id"], offer["ticket"]
        item = self.db.accept(self.provider, uid, ticket, self.route, self.account)
        cancelled, done = threading.Event(), threading.Event()
        self._active_cancel = cancelled
        monitor = threading.Thread(target=self._monitor, args=(uid, cancelled, done), daemon=True)
        monitor.start()
        self._set({**state, "ready": False, "code": "device_provider_busy"})
        try:
            if self.stop.is_set() or self.db.stop.is_set():
                cancelled.set()
                outcome, output = "uncertain", None
            else:
                wait = max(1, min(600, item["deadline"] - int(self.db.clock())))
                try:
                    outcome, output = self.bridge.ask(
                        uid, item["instructions"] + "\n\n" + item["input"], wait, cancel_event=cancelled
                    )
                except Exception:
                    outcome, output = "uncertain", None
                if cancelled.is_set() and outcome == "completed":
                    outcome, output = "uncertain", None
            if outcome not in ("completed", "failed", "uncertain", "quota_exhausted", "login_required"):
                outcome, output = "uncertain", None
            if outcome == "completed":
                try:
                    valid_text(output, OUTPUT_BYTES, "invalid_output")
                except Problem:
                    # Dispatch happened, but the provider did not return a storable answer.
                    outcome = "uncertain"
            if outcome != "completed":
                output = None
            result = self.db.finish(self.provider, uid, ticket, outcome, output, self.route, self.account)
            if outcome == "completed":
                with self._lock:
                    self._reply_seen_at = int(self.db.clock())
            if self.activity is not None and outcome == "completed":
                self.activity.observe("report", result, self.account)
            return True
        finally:
            done.set()
            monitor.join(1)
            self._active_cancel = None

    def _loop(self):
        while not self.stop.is_set() and not self.db.stop.is_set():
            seen = self.db.arrivals()
            try:
                worked = self.once()
                delay = self.BUSY if worked else self.IDLE
            except Exception:
                self._set({"ready": False, "code": "device_unavailable", "provider": self.provider,
                           "transport": self.bridge.target.transport})
                delay = 5.0
            self.db.await_arrival(seen, delay, self.stop.is_set)

    def close(self):
        self.stop.set()
        self.db.rouse()
        if self._active_cancel is not None:
            self._active_cancel.set()
        if self._thread is not None:
            self._thread.join(3)
        self.bridge.close()
        if self._thread is not None:
            self._thread.join(3)
