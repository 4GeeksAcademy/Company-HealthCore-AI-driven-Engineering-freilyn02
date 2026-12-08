"""Every incident status change leaves a metadata-only audit record."""

import json
import logging

from fastapi.testclient import TestClient

from app.core.security import create_access_token
from database import incident_audit_table, incidents_table
from main import app
from models import UserCreate
from users_repository import create_user, find_user_by_email

MARKER = "SYNTHETIC-PATIENT-7Q4Z"
client = TestClient(app)


def _new_incident() -> int:
    created = client.post(
        "/api/incidents",
        json={
            "title": f"Printer jam {MARKER}",
            "description": f"Third floor printer, ref {MARKER}",
            "category": "facility_issue",
            "origin": "internal",
            "branch": "austin_north",
        },
    )
    assert created.status_code == 201, created.text
    return int(created.json()["id"])


def setup_function():
    incident_audit_table.truncate()


def test_a_status_change_writes_one_metadata_only_record(caplog):
    incident_id = _new_incident()
    with caplog.at_level(logging.INFO, logger="incident.audit"):
        response = client.patch(f"/api/incidents/{incident_id}/status", json={"status": "in_progress"})
    assert response.status_code == 200 and response.json()["status"] == "in_progress"

    [record] = incident_audit_table.all()
    assert set(record) == {"timestamp", "event", "incident_id", "from_status", "to_status", "actor"}
    assert (record["incident_id"], record["from_status"], record["to_status"]) == (incident_id, "open", "in_progress")
    assert record["actor"] == "unauthenticated"
    assert MARKER not in json.dumps(record) and MARKER not in caplog.text
    assert [json.loads(r.message)["to_status"] for r in caplog.records] == ["in_progress"]


def test_the_actor_is_recorded_when_a_valid_token_is_sent():
    user = find_user_by_email("audit-tests@synthetic.invalid") or create_user(
        UserCreate(email="audit-tests@synthetic.invalid", password="synthetic-test-password")
    )
    token = create_access_token({"sub": str(user["id"])})
    incident_id = _new_incident()
    client.patch(
        f"/api/incidents/{incident_id}/status", json={"status": "discarded"}, headers={"Authorization": f"Bearer {token}"}
    )
    assert incident_audit_table.all()[0]["actor"] == f"user:{user['id']}"


def test_a_forged_token_is_recorded_as_unauthenticated_and_does_not_block_the_route():
    incident_id = _new_incident()
    response = client.patch(
        f"/api/incidents/{incident_id}/status", json={"status": "in_progress"}, headers={"Authorization": "Bearer forged"}
    )
    assert response.status_code == 200
    assert incident_audit_table.all()[0]["actor"] == "unauthenticated"


def test_a_rejected_transition_changes_nothing_and_writes_no_record():
    incident_id = _new_incident()
    response = client.patch(f"/api/incidents/{incident_id}/status", json={"status": "resolved"})  # open -> resolved
    assert response.status_code == 400
    assert incident_audit_table.all() == []
    assert incidents_table.get(doc_id=incident_id)["status"] == "open"


def test_the_change_is_not_applied_when_the_audit_record_cannot_be_written(monkeypatch):
    import main

    def broken(*args, **kwargs):
        raise RuntimeError("audit store unavailable")

    monkeypatch.setattr(main, "record_status_change", broken)
    incident_id = _new_incident()
    response = TestClient(app, raise_server_exceptions=False).patch(
        f"/api/incidents/{incident_id}/status", json={"status": "in_progress"}
    )
    assert response.status_code == 500
    assert incidents_table.get(doc_id=incident_id)["status"] == "open"
