# Progress — HealthCore

## Completed
- Milestone 3: Talent Pipeline Tracker (`uis/talent-pipeline-tracker`) — candidate list, filters/search, candidate detail, status/stage updates, notes, referral registration and editing. Fully functional against the shared HealthCore playground API.
- Milestone 4: CONTEXT.md, memory-bank/, AGENTS.md, .agents/ (rule + skill), `uis/website` (Home, About, Clinics, Careers), `uis/backoffice` (imports and displays TypeScript script output). All verified running locally.

## In progress
- Nothing currently in progress — Milestone 4 core deliverables are complete.

## Next steps
1. Open PR from `milestone-4` into `main` with screenshots of `uis/website` and `uis/backoffice`, and a link to `AGENTS.md`
2. Submit PR link on campus
## Milestone 8 part 2 (SEC-114): agent harness and guardrails
- Added input/output guardrails, untrusted-content isolation, observability and deterministic tests to the existing LangGraph agent.
- PR: feature/agent-guardrails into feature/mcp-oauth-tools.

## Milestone 10 part 2: WebSocket chat streaming (`feature/websocket-chat`, based on `feature/sse-notifications`)
- The existing LangGraph knowledge agent is exposed as agent_id `compliance_assistant` through `POST /chat/sessions` and `WS /ws/chat/{session_id}` (`services/api/chat/`). Graph, tools and memory logic are unchanged.
- Auth: same JWT, sent as the first frame `{"event":"auth","data":{"token":...}}`; close 4401 (auth), 4403 (not the owner), 4404 (unknown session). Sessions are in memory (lost on restart), as is the `chat.<session_id>` pub/sub.
- Streaming: `agent/memory/llm.py` streams only the `generate_turn` call when a token sink is installed; `chat/reply_stream.py` extracts the `reply` text and releases it through a hold-back buffer in front of `guard_output`. Interrupt closes the provider response via a `threading.Event`; the partial message is kept as `interrupted`.
- UI: `KnowledgeAssistant.tsx` now uses the WebSocket (page moved under `(authenticated)`), with backoff reconnect on the same session_id and `session_snapshot` rehydration.
- Known gaps: `/agent/query` and `/knowledge/query` still have no auth; an interrupt that arrives while the model is silent takes effect at the next streamed line; an interrupt arriving after generation finished lets that turn complete.

## NIST security practices (`feature/nist-security-practices`)
- A. Test baseline: supplier tests authenticate, `pandas` declared, NLTK `punkt_tab` fetched in the devcontainer. Suite: 533 passed, 1 skipped (live eval).
- B. No PHI in logs: guardrail events, agent traces, the memory audit log and the MCP `input_summary` are metadata only (ids, route, nodes, guardrail, outcome, lengths). Tests send a synthetic marker through every path (`tests/security/test_no_phi_in_logs.py`).
- C. Prompt injection: `tests/security/test_prompt_injection.py` covers both briefing cases with synthetic identifiers. Added: refusal of requests for a patient's SSN/DOB/MRN, the input guard on `/knowledge/query`, a 500-character limit on `/agent/query`, neutralization of directives, HTML comments and zero-width text in retrieved documents, and the same sanitizer on approved memories. `data/pipelines` (RAG, RFP) remains not verified.
- D. Rate limiting: per-user sliding window (`services/api/app/core/rate_limit.py`, in process memory, env-configurable) on `/agent/query`, `/knowledge/query`, RFP upload and generate (429 + Retry-After) and on chat messages and interrupts (error frame `rate_limited` with `retry_after`). Single-process only: move the counters to Redis before running several workers.
- E. Irreversible actions: MCP `manage_incident_ticket` create/update are disabled by default (`MCP_ENABLE_INCIDENT_WRITES=true` to enable; an operator switch, NOT a human confirmation). Every incident status change writes a metadata-only record (`incident_audit` table + `incident.audit` log) before the change; it records the change, it does not ask anyone to approve it. The section 5 flows of the briefing (SOAP notes, patient notifications, history sharing, referral status) have no code in this repo: not implemented.
- F. Environment variables: `docs/security/environment-variables.md` lists every variable verified in the code. The `.env.example` files (`services/api`, `mcps/company-tools`, and a new one for `uis/backoffice`) are excluded by the content policy and were NOT created or updated; variables read in `data/pipelines` are not verified.
- G. Guard gap verified with tests: SSN requests by plain name were already blocked; DOB, MRN and member-id requests by plain two-word name were NOT (now blocked). Known limit: a one-word name ("dob of john") and a name after a generic word still pass.
- H. DELETE confirmation: `DELETE /users/{id}` and `DELETE /suppliers/{id}` require `X-Confirm-Action: delete` (428 otherwise, after authentication). The backoffice gets a Delete button on the supplier table behind a confirmation dialog (`ConfirmDialog.tsx`); there was no delete UI before and there is still none for users. The header is NOT a security boundary: an API client can set it itself.
- I. `docs/security/ai-inventory.md`: components, owners (proposed), third parties; BAA/DPA marked "not verified"; the briefing's clinical assistant, referral workflow and access audit log are "not implemented".
- K. Evidence in `docs/security/evidence/`: `prompt-injection-before.txt` (24 failed on 5ffdd4c), `prompt-injection-after.txt` (63 passed), `rate-limit-tests.txt`, `sample-agent-trace.json` (synthetic question, metadata only; produced with stubbed retrieval, model and MCP).
- J. `docs/security/nist-report.md`: six NIST functions with evidence and prioritized actions (owners proposed), the "no PHI in logs" Protect item with the places PHI can still be stored, briefing section 5 (all four flows not implemented), HIPAA and UK GDPR as separate regimes, open gaps and the content-policy areas as not verified.
