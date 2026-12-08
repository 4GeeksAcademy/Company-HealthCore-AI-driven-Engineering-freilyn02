from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from agent.graph import run_agent
from agent.harness import observability
from app.core.deps import get_current_user
from app.core.rate_limit import rate_limit

# Every route here spends LLM / MCP-tool budget or exposes operational data, so the whole
# router requires a valid JWT (OWASP A01 - fixed in the security audit).
router = APIRouter(
    prefix="/agent",
    tags=["agent"],
    dependencies=[Depends(get_current_user)],
)


MAX_QUESTION_CHARS = 500  # same limit as POST /knowledge/query and the chat WebSocket


class AgentQuery(BaseModel):
    question: str = Field(max_length=MAX_QUESTION_CHARS)
    # MEM-092: send the SAME session_id on every message of a conversation to enable memory
    # (propose -> confirm -> remember). Without it the agent behaves exactly as before.
    session_id: str | None = Field(
        default=None,
        pattern=r"^[A-Za-z0-9_-]{8,64}$",
        description="Conversation id (8-64 chars: letters, digits, '-' or '_').",
    )


@router.post("/query", dependencies=[Depends(rate_limit("agent"))])
def agent_query(body: AgentQuery):
    run_id, state = run_agent(body.question, session_id=body.session_id)
    error = state.get("error")
    if error == "empty_question":
        raise HTTPException(status_code=400, detail="The question cannot be empty.")
    if error:
        stage = "retrieval" if error == "retrieval_failed" else "generation"
        raise HTTPException(
            status_code=502,
            detail=f"Agent failed during {stage}. Check trace {run_id}.",
        )
    response = {"answer": state["answer"], "trace_id": run_id}
    if body.session_id:
        response["session_id"] = body.session_id
    guard = state.get("guard_decision") or {}
    if guard.get("action", "allow") != "allow":
        # Tells the client the guardrail layer intervened (block or casual redirect).
        response["guardrail"] = {
            "action": guard["action"],
            "guardrail": guard["guardrail"],
            "failure_type": guard["failure_type"],
        }
    return response


@router.get("/guardrails/summary")
def guardrails_summary():
    """How many times each guardrail fired since the API started (SEC-114)."""
    return observability.summary()