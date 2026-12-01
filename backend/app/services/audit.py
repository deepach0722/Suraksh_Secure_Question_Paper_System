import json
from datetime import datetime, timezone
from pathlib import Path

import httpx

from ..config import settings


class AuditService:
    """Audit adapter.

    If FABRIC_AUDIT_URL is configured, the event is POSTed to that Hyperledger
    Fabric gateway endpoint. Otherwise an append-only JSONL ledger is used so
    development remains runnable without a Fabric network.
    """

    def __init__(self):
        self.path = Path(settings.storage_dir) / "audit_ledger.jsonl"
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def record(self, event: dict):
        if settings.fabric_audit_url:
            try:
                response = httpx.post(settings.fabric_audit_url, json={"timestamp": datetime.now(timezone.utc).isoformat(), **event}, timeout=5)
                response.raise_for_status()
                mode = "hyperledger-fabric"
            except Exception as exc:
                payload = {"timestamp": datetime.now(timezone.utc).isoformat(), **event, "fabric_error": str(exc)}
                mode = "local-audit-fallback"
                self._append_local(payload)
                return {"mode": mode, "record": payload}
        else:
            mode = "local-audit-fallback"
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            **event,
        }
        self._append_local(payload)
        return {"mode": mode, "record": payload}

    def record_local(self, event: dict):
        """Write locally without attempting any external audit integration."""
        payload = {"timestamp": datetime.now(timezone.utc).isoformat(), **event}
        self._append_local(payload)
        return {"mode": "local-audit-fallback", "record": payload}

    def _append_local(self, payload):
        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(payload, separators=(",", ":")) + "\n")

    def list_events(self, limit: int | None = 300):
        """Return the latest locally mirrored records for the master dashboard."""
        if not self.path.exists():
            return []

        events = []
        with self.path.open("r", encoding="utf-8") as f:
            for line in f:
                try:
                    events.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        latest = events[-limit:] if limit is not None else events
        return list(reversed(latest))
