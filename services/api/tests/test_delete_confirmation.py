"""Every DELETE route requires `X-Confirm-Action: delete`. Without it nothing is deleted (428)."""

from fastapi.testclient import TestClient

from app.core.security import create_access_token
from database import suppliers_table
from main import app
from models import UserCreate
from users_repository import create_user, find_user_by_email, get_user

CONFIRM = {"X-Confirm-Action": "delete"}


def _user(email: str) -> dict:
    return find_user_by_email(email) or create_user(UserCreate(email=email, password="synthetic-test-password"))


def _headers(user: dict) -> dict:
    return {"Authorization": f"Bearer {create_access_token({'sub': str(user['id'])})}"}


def _client_for(email: str) -> tuple[TestClient, dict]:
    user = _user(email)
    return TestClient(app, headers=_headers(user)), user


def _new_supplier(client) -> int:
    created = client.post("/suppliers", json={"name": "Test Supplier", "country": "US", "categories": ["Lab Supplies"], "rate": 10.0})
    assert created.status_code == 201
    return created.json()["id"]


def test_delete_supplier_without_the_header_is_rejected_and_deletes_nothing():
    client, _ = _client_for("confirm-tests@synthetic.invalid")
    supplier_id = _new_supplier(client)

    for headers in ({}, {"X-Confirm-Action": "yes"}, {"X-Confirm-Action": ""}):
        response = client.delete(f"/suppliers/{supplier_id}", headers=headers)
        assert response.status_code == 428 and "X-Confirm-Action" in response.json()["detail"]
    assert suppliers_table.get(doc_id=supplier_id) is not None

    assert client.delete(f"/suppliers/{supplier_id}", headers=CONFIRM).status_code == 204
    assert suppliers_table.get(doc_id=supplier_id) is None


def test_delete_user_without_the_header_is_rejected_and_deletes_nothing():
    client, user = _client_for("confirm-delete-self@synthetic.invalid")
    assert client.delete(f"/users/{user['id']}").status_code == 428
    assert get_user(user["id"]) is not None

    assert client.delete(f"/users/{user['id']}", headers=CONFIRM).status_code == 204
    assert get_user(user["id"]) is None


def test_the_confirmation_does_not_replace_authorization():
    client, _ = _client_for("confirm-tests@synthetic.invalid")
    other = _user("confirm-victim@synthetic.invalid")
    # header present, but the caller is neither the user nor an admin
    assert client.delete(f"/users/{other['id']}", headers=CONFIRM).status_code == 403
    assert get_user(other["id"]) is not None
    # anonymous callers get 401 before the confirmation is even checked
    assert TestClient(app).delete(f"/users/{other['id']}", headers=CONFIRM).status_code == 401
    assert TestClient(app).delete("/suppliers/1").status_code == 401


def test_the_header_is_case_insensitive_in_name_and_value():
    client, _ = _client_for("confirm-tests@synthetic.invalid")
    supplier_id = _new_supplier(client)
    assert client.delete(f"/suppliers/{supplier_id}", headers={"x-confirm-action": " DELETE "}).status_code == 204


def test_cors_preflight_allows_the_confirmation_header():
    response = TestClient(app).options(
        "/suppliers/1",
        headers={
            "Origin": "http://localhost:3000",
            "Access-Control-Request-Method": "DELETE",
            "Access-Control-Request-Headers": "authorization,x-confirm-action",
        },
    )
    assert response.status_code == 200
    assert "DELETE" in response.headers["access-control-allow-methods"] or response.headers["access-control-allow-methods"] == "*"
    allowed = response.headers["access-control-allow-headers"].lower()
    assert "x-confirm-action" in allowed or allowed == "*"
    assert response.headers["access-control-allow-origin"] == "http://localhost:3000"


def test_every_delete_route_in_the_app_requires_the_confirmation():
    from app.core.confirmation import require_delete_confirmation

    delete_routes = [r for r in app.routes if "DELETE" in getattr(r, "methods", set())]
    assert delete_routes, "no DELETE routes found"
    for route in delete_routes:
        calls = [d.call for d in route.dependant.dependencies]
        assert require_delete_confirmation in calls, f"DELETE {route.path} has no confirmation"


def test_the_backoffice_sends_deletes_only_from_the_confirmation_dialog():
    """The backoffice has no JS test runner: this guards the wiring at source level.
    Only deleteSupplier may send a DELETE, and its only caller must sit behind ConfirmDialog."""
    from pathlib import Path

    ui = Path(__file__).resolve().parents[3] / "uis" / "backoffice"
    sources = [p for folder in ("app", "components", "lib", "services") for p in (ui / folder).rglob("*.ts*")]
    senders = [p.name for p in sources if '"DELETE"' in p.read_text()]
    assert senders == ["suppliers.ts"]

    callers = [p for p in sources if "deleteSupplier(" in p.read_text() and p.name != "suppliers.ts"]
    assert [p.name for p in callers] == ["SupplierTable.tsx"]
    table = callers[0].read_text()
    assert "<ConfirmDialog" in table and "setPendingDelete(s)" in table
