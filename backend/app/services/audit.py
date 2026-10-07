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
        payload = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            **event,
        }
        if settings.fabric_audit_url:
            try:
                response = httpx.post(settings.fabric_audit_url, json=payload, timeout=5)
                response.raise_for_status()
                return {"mode": "hyperledger-fabric", "record": payload}
            except Exception as exc:
                payload["fabric_error"] = str(exc)

        with self.path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(payload, separators=(",", ":")) + "\n")
        return {"mode": "local-audit-fallback", "record": payload}
