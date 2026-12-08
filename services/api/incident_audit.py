"""Audit record for every incident status change.

METADATA ONLY: who (a user id, or "unauthenticated" because the incident routes are public), when,
which incident id, and the status before and after. Never the title, the description or any
other free text: the incident manager must not hold patient data, and an audit log must not
become a second place where it could leak.

This records that a change happened. It does not ask anyone to confirm it, and it does not stop it.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from database import incident_audit_table

logger = logging.getLogger("incident.audit")

UNAUTHENTICATED = "unauthenticated"


def record_status_change(incident_id: int, from_status: str, to_status: str, user: dict | None) -> dict:
    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "event": "status_changed",
        "incident_id": incident_id,
        "from_status": from_status,
        "to_status": to_status,
        "actor": f"user:{user['id']}" if user else UNAUTHENTICATED,
    }
    incident_audit_table.insert(record)
    logger.info(json.dumps(record))
    return record
