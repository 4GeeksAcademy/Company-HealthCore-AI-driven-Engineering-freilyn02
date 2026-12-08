"""Knowledge base endpoint: answers questions with the RAG pipeline.

    POST /knowledge/query   {"question": "..."}  ->  {"answer": "..."}

All retrieval and generation logic lives in data/pipelines/rag.py; this module is only
the HTTP surface (validation, error mapping and the response shape).

The router requires a valid JWT: anonymous callers must not be able to spend LLM and
vector-database budget (OWASP A01 - fixed in the security audit).
"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, field_validator
from qdrant_client.http.exceptions import ResponseHandlingException, UnexpectedResponse

from agent.harness import observability
from agent.harness.input_guards import check_input
from app.core.deps import get_current_user
from app.core.rate_limit import rate_limit

# data/ lives at the repository root, outside services/api, so it is not importable by
# default. The root is appended (not inserted first) so it can never shadow this service's
# own modules.
REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.append(str(REPO_ROOT))

from data.pipelines.rag import query as rag_query  # noqa: E402 - needs the path above

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/knowledge",
    tags=["knowledge"],
    dependencies=[Depends(get_current_user)],
)

MAX_QUESTION_CHARS = 500


class KnowledgeQueryRequest(BaseModel):
    question: str

    @field_validator("question")
    @classmethod
    def validate_question(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("question must not be empty")
        if len(value) > MAX_QUESTION_CHARS:
            raise ValueError(f"question must be at most {MAX_QUESTION_CHARS} characters")
        return value


class KnowledgeQueryResponse(BaseModel):
    answer: str


@router.post("/query", response_model=KnowledgeQueryResponse, dependencies=[Depends(rate_limit("knowledge"))])
def query_knowledge_base(payload: KnowledgeQueryRequest) -> KnowledgeQueryResponse:
    """Return the generated answer for a question about HealthCore's policies."""
    # Same input guard as the agent and the chat: an override attempt, patient data or a request
    # for a patient identifier never reaches retrieval or the model. Only the length is logged.
    decision = check_input(payload.question)
    if decision.action == "block":
        observability.record_event(
            decision.guardrail or "input_guard", decision.failure_type or "content", "block", len(payload.question)
        )
        return KnowledgeQueryResponse(answer=decision.message or "That question was blocked.")
    try:
        answer = rag_query(payload.question)
    except (httpx.HTTPError, ResponseHandlingException, UnexpectedResponse):
        # The embeddings/LLM gateway or Qdrant is unreachable or failed. The question is
        # deliberately not logged: patients may type personal details into it.
        logger.exception("Knowledge base query failed")
        raise HTTPException(
            status_code=503,
            detail="The knowledge base is temporarily unavailable. Please try again in a moment.",
        )
    return KnowledgeQueryResponse(answer=answer)