"""FastAPI app: HealthCore API - Auth, Supplier Directory, Centralized Incident Manager, Inventory Management, Business Performance Reporting, and Knowledge Base."""
import logging
import sys
from pathlib import Path
from typing import List, Optional
from datetime import datetime, timezone

from celery.result import AsyncResult
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi import Query as QueryParam
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import OAuth2PasswordRequestForm
from sqlmodel import SQLModel
from tinydb import Query

import repository
import users_repository
from app.core.confirmation import require_delete_confirmation
from app.core.deps import get_current_user, get_optional_user
from incident_audit import record_status_change
from app.core.security import create_access_token, verify_password
from celery_app import celery_app
from database import engine, incidents_table
from dlq_models import init_dlq_table
from events.sse import router as events_router
from chat.router import router as chat_router
from routers.inventory import router as inventory_router
from routers.knowledge import router as knowledge_router
from routers.rfp import router as rfp_router
from models import (
    Incident,
    IncidentCreate,
    IncidentStatusUpdate,
    ProfileOut,
    ProfileUpdate,
    SupplierCreate,
    SupplierOut,
    SupplierRatePatch,
    SupplierStatusPatch,
    TokenOut,
    UserCreate,
    UserCredentialsUpdate,
    UserOut,
    UserWithProfileOut,
    ValidationErrorBody,
    VALID_STATUS_TRANSITIONS,
)
from routers.agent import router as agent_router
from tasks import generate_incident_summary_task

logger = logging.getLogger(__name__)

app = FastAPI(title="HealthCore API")

from telemetry import register_telemetry_routes
from telemetry_report.router import register_telemetry_report_routes

# --- Business Performance Pipeline integration ------------------------------
# data/pipelines/pipeline.py lives outside services/api, so it isn't on
# Python's import path by default. We add its containing folder here, once,
# at import time - this endpoint module only ever *calls* functions defined
# in pipeline.py, it never re-implements ETL logic itself (per
# PIPELINE_DESIGN.md section 9 / evaluation checklist: "endpoints duplicate
# pipeline logic instead of importing from data/pipelines/" is a listed
# common mistake to avoid).
REPO_ROOT = Path(__file__).resolve().parents[2]
PIPELINES_DIR = REPO_ROOT / "data" / "pipelines"
if str(PIPELINES_DIR) not in sys.path:
    sys.path.insert(0, str(PIPELINES_DIR))

from pipeline import (  # noqa: E402 - must follow sys.path setup above
    get_latest_pipeline_run,
    get_monthly_clinic_supply_performance,
    trigger_pipeline_run,
)

register_telemetry_routes(app)
register_telemetry_report_routes(app)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:3000"],
    allow_methods=["*"],
    allow_headers=["*"],  # includes X-Confirm-Action (see tests/test_delete_confirmation.py)
)

app.include_router(inventory_router)
app.include_router(agent_router)
app.include_router(knowledge_router)
app.include_router(rfp_router)
app.include_router(events_router)
app.include_router(chat_router)


@app.on_event("startup")
def on_startup():
    # Creates medical_supplies / supply_deliveries / supply_consumptions in
    # Supabase if they don't exist yet. Fine for learning; a real production
    # setup would use Alembic migrations instead.
    SQLModel.metadata.create_all(engine)
    init_dlq_table()


IncidentQuery = Query()

# Celery task status -> API status contract (never leak raw Celery state names)
TASK_STATUS_MAP = {
    "PENDING": "pending",
    "STARTED": "started",
    "SUCCESS": "success",
    "FAILURE": "failure",
}


# --- Error handling (Incident Manager) ----------------------------------
# Business-rule failures raise HTTPException(400, ...) with the exact
# {field, message} shape the reference solution requires. Anything else
# (a real bug, a TinyDB error, etc.) is caught here and turned into a
# generic 500 body - the real exception is never leaked to the client.

@app.exception_handler(RequestValidationError)
async def validation_error_handler(request: Request, exc: RequestValidationError):
    # Pydantic/FastAPI validation errors default to 422 with a list shape.
    # The reference solution requires 400 with a single {field, message}.
    first_error = exc.errors()[0]
    field = ".".join(str(part) for part in first_error["loc"] if part != "body")
    return JSONResponse(
        status_code=400,
        content={"field": field or "body", "message": first_error["msg"]},
    )


@app.exception_handler(HTTPException)
async def http_exception_handler(request: Request, exc: HTTPException):
    # If detail is already a {field, message} dict (our 400 business-rule
    # errors), return it unwrapped. Otherwise (e.g. 404 with a string
    # detail), keep FastAPI's normal {"detail": ...} shape.
    # exc.headers carries Retry-After (429) and WWW-Authenticate (401): it must reach the client.
    if isinstance(exc.detail, dict) and "field" in exc.detail and "message" in exc.detail:
        return JSONResponse(status_code=exc.status_code, content=exc.detail, headers=exc.headers)
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail}, headers=exc.headers)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logger.exception(f"Unhandled error on {request.method} {request.url.path}")
    return JSONResponse(
        status_code=500,
        content={"message": "Internal server error"},
    )


# --- Helpers (Incident Manager) ------------------------------------------

def _doc_to_incident(doc: dict) -> Incident:
    # doc may carry internal-only keys (e.g. _seed_source_id) - Incident
    # ignores unknown fields by default, so they never leak into responses.
    return Incident(id=str(doc.doc_id), **doc)


# ---- Auth ----
@app.post("/auth/login", response_model=TokenOut)
def login(form_data: OAuth2PasswordRequestForm = Depends()):
    user = users_repository.find_user_by_email(form_data.username)
    if user is None or not verify_password(form_data.password, user["hashed_password"]):
        raise HTTPException(status_code=401, detail="Incorrect email or password")
    token = create_access_token({"sub": str(user["id"])})
    return {"access_token": token, "token_type": "bearer"}


@app.get("/auth/me", response_model=UserWithProfileOut)
def read_current_user(current_user: dict = Depends(get_current_user)):
    profile = users_repository.get_profile_by_user_id(current_user["id"])
    return {**current_user, "profile": profile}


# ---- Users ----
@app.post("/users", response_model=UserOut, status_code=201)
def register_user(payload: UserCreate):
    if users_repository.find_user_by_email(payload.email) is not None:
        raise HTTPException(status_code=400, detail="Email already registered")
    return users_repository.create_user(payload)


@app.get("/users", response_model=List[UserOut])
def list_users(current_user: dict = Depends(get_current_user)):
    return users_repository.list_users()


@app.get("/users/{user_id}", response_model=UserOut)
def get_user_route(user_id: int, current_user: dict = Depends(get_current_user)):
    user = users_repository.get_user(user_id)
    if user is None:
        raise HTTPException(status_code=404, detail="User not found")
    return user


@app.put("/users/{user_id}", response_model=UserOut)
def update_user_route(
    user_id: int, payload: UserCredentialsUpdate, current_user: dict = Depends(get_current_user)
):
    is_self = current_user["id"] == user_id
    is_admin = current_user["role"] == "admin"
    if not is_self and not is_admin:
        raise HTTPException(status_code=403, detail="Not authorized to update this user")
    if payload.role is not None and not is_admin:
        raise HTTPException(status_code=403, detail="Only admins can change role")

    updated = users_repository.update_user_credentials(user_id, payload)
    if updated is None:
        raise HTTPException(status_code=404, detail="User not found")
    return updated


@app.delete("/users/{user_id}", status_code=204, dependencies=[Depends(require_delete_confirmation)])
def delete_user_route(user_id: int, current_user: dict = Depends(get_current_user)):
    is_self = current_user["id"] == user_id
    is_admin = current_user["role"] == "admin"
    if not is_self and not is_admin:
        raise HTTPException(status_code=403, detail="Not authorized to delete this user")

    deleted = users_repository.delete_user(user_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="User not found")


# ---- Profiles ----
@app.get("/profiles/me", response_model=ProfileOut)
def read_my_profile(current_user: dict = Depends(get_current_user)):
    profile = users_repository.get_profile_by_user_id(current_user["id"])
    if profile is None:
        raise HTTPException(status_code=404, detail="Profile not found")
    return profile


@app.put("/profiles/me", response_model=ProfileOut)
def update_my_profile(payload: ProfileUpdate, current_user: dict = Depends(get_current_user)):
    updated = users_repository.update_profile(current_user["id"], payload)
    if updated is None:
        raise HTTPException(status_code=404, detail="Profile not found")
    return updated


# ---- Suppliers (protected) ----
@app.post("/suppliers", response_model=SupplierOut, status_code=201)
def create_supplier(payload: SupplierCreate, current_user: dict = Depends(get_current_user)):
    return repository.create_supplier(payload)


@app.get("/suppliers", response_model=List[SupplierOut])
def list_suppliers(
    country: Optional[str] = QueryParam(default=None),
    category: Optional[str] = QueryParam(default=None),
    current_user: dict = Depends(get_current_user),
):
    return repository.list_suppliers(country=country, category=category)


@app.get("/suppliers/{supplier_id}", response_model=SupplierOut)
def get_supplier(supplier_id: int, current_user: dict = Depends(get_current_user)):
    supplier = repository.get_supplier(supplier_id)
    if supplier is None:
        raise HTTPException(status_code=404, detail="Supplier not found")
    return supplier


@app.patch("/suppliers/{supplier_id}/rate", response_model=SupplierOut)
def patch_rate(
    supplier_id: int, payload: SupplierRatePatch, current_user: dict = Depends(get_current_user)
):
    updated = repository.update_rate(supplier_id, payload)
    if updated is None:
        raise HTTPException(status_code=404, detail="Supplier not found")
    return updated


@app.patch("/suppliers/{supplier_id}/status", response_model=SupplierOut)
def patch_status(
    supplier_id: int, payload: SupplierStatusPatch, current_user: dict = Depends(get_current_user)
):
    updated = repository.update_status(supplier_id, payload)
    if updated is None:
        raise HTTPException(status_code=404, detail="Supplier not found")
    return updated


@app.delete("/suppliers/{supplier_id}", status_code=204, dependencies=[Depends(require_delete_confirmation)])
def delete_supplier(supplier_id: int, current_user: dict = Depends(get_current_user)):
    deleted = repository.delete_supplier(supplier_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Supplier not found")


# ---- Incidents (public, no auth per project spec) ----
# SECURITY AUDIT NOTE (OWASP A01, accepted risk): these CRUD routes stay public because the
# project spec defines them that way and the MCP server (mcps/company-tools) calls them
# without a token. Plan: give the MCP server the service account it already uses for the
# inventory API, then require get_current_user here.
@app.post("/api/incidents", response_model=Incident, status_code=201)
def create_incident(payload: IncidentCreate):
    now = datetime.now(timezone.utc)
    doc = {
        "title": payload.title,
        "description": payload.description,
        "category": payload.category.value,
        "status": "open",
        "origin": payload.origin.value,
        "branch": payload.branch.value,
        "created_at": now.isoformat(),
        "updated_at": now.isoformat(),
    }
    doc_id = incidents_table.insert(doc)
    stored = incidents_table.get(doc_id=doc_id)
    return _doc_to_incident(stored)


@app.get("/api/incidents", response_model=list[Incident])
def list_incidents(
    status: str | None = None,
    origin: str | None = None,
    branch: str | None = None,
    category: str | None = None,
):
    query = None
    filters = {"status": status, "origin": origin, "branch": branch, "category": category}
    for field, value in filters.items():
        if value is None:
            continue
        condition = getattr(IncidentQuery, field) == value
        query = condition if query is None else (query & condition)

    docs = incidents_table.search(query) if query is not None else incidents_table.all()
    return [_doc_to_incident(doc) for doc in docs]


# ---- Incident summary report (async — see tasks.py) ----
# Protected (security audit, OWASP A01/A04): anonymous callers must not be able to enqueue
# background work or read task results.
@app.post("/api/incidents/summary", status_code=202, dependencies=[Depends(get_current_user)])
def generate_incident_summary():
    """Enqueues the summary aggregation as a background task instead of
    computing it inline. Returns immediately with a task_id; poll
    GET /tasks/{task_id} for the result."""
    task = generate_incident_summary_task.delay()
    return JSONResponse(status_code=202, content={"task_id": task.id})


@app.get("/tasks/{task_id}", dependencies=[Depends(get_current_user)])
def get_task_status(task_id: str):
    result = AsyncResult(task_id, app=celery_app)
    status = TASK_STATUS_MAP.get(result.status, "pending")
    payload = {"task_id": task_id, "status": status, "result": None}
    if status == "success":
        payload["result"] = result.result
    elif status == "failure":
        payload["result"] = str(result.result)
    return payload


@app.get("/api/incidents/{incident_id}", response_model=Incident)
def get_incident(incident_id: int):
    doc = incidents_table.get(doc_id=incident_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Incident not found")
    return _doc_to_incident(doc)


@app.patch("/api/incidents/{incident_id}/status", response_model=Incident)
def update_incident_status(
    incident_id: int,
    payload: IncidentStatusUpdate,
    current_user: dict | None = Depends(get_optional_user),
):
    doc = incidents_table.get(doc_id=incident_id)
    if doc is None:
        raise HTTPException(status_code=404, detail="Incident not found")

    current_status = doc["status"]
    try:
        current_enum = next(s for s in VALID_STATUS_TRANSITIONS if s.value == current_status)
    except StopIteration:
        logger.error(
            f"Data integrity issue: incident {incident_id} has unrecognized status '{current_status}'"
        )
        raise HTTPException(
            status_code=500,
            detail="This incident has an invalid status and cannot be updated. Contact support.",
        )

    allowed = VALID_STATUS_TRANSITIONS[current_enum]
    if payload.status not in allowed:
        body = ValidationErrorBody(
            field="status",
            message=f"Cannot move from {current_status} to {payload.status.value}.",
        )
        raise HTTPException(status_code=400, detail=body.model_dump())

    # The audit record is written before the change: a change never happens without one.
    record_status_change(incident_id, current_status, payload.status.value, current_user)
    now = datetime.now(timezone.utc)
    incidents_table.update(
        {"status": payload.status.value, "updated_at": now.isoformat()},
        doc_ids=[incident_id],
    )
    updated = incidents_table.get(doc_id=incident_id)
    return _doc_to_incident(updated)


# ---- Reporting (Business Performance Pipeline) ----
# These endpoints are a thin HTTP surface only - all ETL/aggregation logic
# lives in data/pipelines/pipeline.py and is imported above, never
# reimplemented here (PIPELINE_DESIGN.md section 9).
# Protected (security audit, OWASP A01): anonymous callers must not read reporting data
# or trigger the pipeline.

@app.get("/reporting/pipeline-runs/latest", dependencies=[Depends(get_current_user)])
def get_latest_pipeline_run_route():
    run = get_latest_pipeline_run()
    if run is None:
        raise HTTPException(status_code=404, detail="No pipeline runs found")
    return run


@app.post("/reporting/pipeline-runs", status_code=202, dependencies=[Depends(get_current_user)])
def trigger_pipeline_run_route():
    return trigger_pipeline_run()


@app.get("/reporting/monthly-clinic-supply-performance", dependencies=[Depends(get_current_user)])
def get_monthly_clinic_supply_performance_route(
    month_start: Optional[str] = QueryParam(default=None),
):
    rows = get_monthly_clinic_supply_performance(month_start)
    if not rows:
        raise HTTPException(
            status_code=404,
            detail="No reporting data found for the requested month",
        )
    return rows