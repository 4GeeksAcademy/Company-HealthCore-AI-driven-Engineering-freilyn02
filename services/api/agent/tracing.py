import json
import os
from pathlib import Path

TRACE_DIR = Path(os.getenv("AGENT_TRACE_DIR", "data/eval/traces"))

# graph node -> the data source it represents in the trace
SOURCE_BY_NODE = {
    "retrieve": "rag",
    "lookup_ticket": "ticket_tool",
    "lookup_inventory": "inventory_tool",
}


def sources_used(trace_steps: list[dict]) -> list[str]:
    """Which sources ran and in what order, e.g. ["ticket_tool", "rag"]."""
    return [SOURCE_BY_NODE[s["node"]] for s in trace_steps if s["node"] in SOURCE_BY_NODE]


def save_trace(run_id: str, state: dict) -> Path:
    """Persist one run as a JSON file so it can be queried after the run.

    The trace is METADATA ONLY: ids, route, nodes, tools, guardrail names, outcomes and text
    lengths. The question and the answer are never written (they may contain PHI).
    """
    TRACE_DIR.mkdir(parents=True, exist_ok=True)
    path = TRACE_DIR / f"{run_id}.json"
    steps = state.get("trace_steps", [])
    payload = {
        "run_id": run_id,
        "question_length": len(state.get("question") or ""),
        "guard_decision": state.get("guard_decision"),  # input guard verdict (SEC-114)
        "route": state.get("route"),
        "route_rationale": (state.get("route_decision") or {}).get("rationale"),
        "sources_used": sources_used(steps),  # which source(s) ran, in order
        "rag_executed": any(s["node"] == "retrieve" for s in steps),
        "answer_length": len(state.get("answer") or ""),
        "error": state.get("error"),
        "trace_steps": steps,  # per-tool HTTP outcome lives in each step's "outcome"
    }
    path.write_text(json.dumps(payload, indent=2, ensure_ascii=False))
    return path


def load_trace(run_id: str) -> dict:
    return json.loads((TRACE_DIR / f"{run_id}.json").read_text())