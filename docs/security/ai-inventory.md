# AI components inventory

**Branch:** `feature/nist-security-practices`  **Basis:** the code in this repository as of the commit that adds this file.
**Owners are proposed**, not assigned by anyone with authority to do so. Confirm them before relying on this table.
**Contracts:** no Business Associate Agreement (BAA, HIPAA) or Data Processing Agreement (DPA, UK GDPR) is claimed
anywhere in this file. Wherever one would be needed, the status is **not verified**: nothing in this repository shows
whether one exists.

**Not verified (content policy):** `data/pipelines/**` (the RAG code and the RFP intake, response and approval pipelines),
`data/raw`, `data/eval` and every `.env.example` are excluded by the organization's content policy and were not read.
Where a component depends on them, the row says so.

Technical owner for every component: **Freily Rodriguez, AI Engineering (proposed).**

## 1. Components that exist in the code

| # | Component | Where | Business owner (role, proposed) | Data touched | Main risk |
|---|---|---|---|---|---|
| 1 | Knowledge agent (LangGraph): input guard, router, tools, output guard | `services/api/agent/`, `POST /agent/query` | Compliance Officer | Staff question text; retrieved policy chunks; ticket status and stock levels from MCP; approved memories | PHI typed into a question and sent to the model provider; prompt injection through retrieved text |
| 2 | RAG over the company knowledge base | `POST /knowledge/query`; code in `data/pipelines/rag.py` (**not verified**); documents in `docs/company-knowledge-base/` (four administrative policies) | Head of Patient Coordination (content) | Staff question text; policy documents in the vector database | Indirect prompt injection from a tampered document; stale policy treated as current. Retrieval and prompt construction are **not verified** |
| 3 | MCP server `company-tools` | `mcps/company-tools/` | Clinical Operations Manager (incidents), Supply Chain Manager (inventory) | Incident ticket id, title, status, category, origin, branch (never the description); product names, SKUs and stock | Writes by an over-scoped token; free text in incident titles; wrong audience or scope on a token |
| 4 | Agent memory (propose, confirm, remember) | `services/api/agent/memory/` | Compliance Officer | Short operational facts approved by a user; pending proposals (the proposed fact and the source message, kept in Redis until answered or for up to 30 minutes); metadata-only audit records | Patient information stored as a "fact"; a poisoned memory steering the model; memory shared across all users (no per-user or per-clinic scoping) |
| 5 | WebSocket chat | `services/api/chat/`, `WS /ws/chat/{id}`, agent id `compliance_assistant` | Compliance Officer | Messages and streamed answers (kept in process memory, lost on restart); question text sent to the model | PHI in chat history held in memory; no per-clinic access rule; load on the model through long sessions |
| 6 | RFP workflows (intake, response generator/evaluator, approval) | `services/api/routers/rfp.py` (read); pipelines in `data/pipelines/rfp_*` (**not verified**) | Head of Sales and Contracts | Uploaded RFP PDFs (stored on disk under `data/raw`), extracted text sent to the model, drafts, approval decisions | PHI inside an uploaded PDF reaching the model; any authenticated user can list every ticket; internals **not verified** |

### Third-party providers and who owns each control

| Provider / dependency | Used by | Status of contract | Who owns the control (proposed) |
|---|---|---|---|
| Language model provider (chat completions and embeddings) behind a configurable gateway (`_generation_settings`, in `data/pipelines/rag.py`, **not verified**) | 1, 2, 4, 5, 6 | BAA: **not verified**. DPA: **not verified**. Provider name and region: **not verified** | Contract (BAA/DPA): Compliance Officer with Legal. Which data may be sent and key storage: AI Engineering |
| OIDC identity provider (`OIDC_ISSUER`), issues the MCP access tokens | 3 | **not verified** (issuer is configuration) | Identity and scopes: AI Engineering. Contract: Compliance Officer |
| Qdrant vector database (container `qdrant/qdrant`, bound to `127.0.0.1`) | 2, 1 | Self-hosted in `docker-compose.yml`: no third party in this repo | Infrastructure Operations (proposed) |
| Redis (container `redis:7-alpine`, bound to `127.0.0.1`): memory store, pending proposals, memory audit, Celery broker | 4 | Self-hosted in `docker-compose.yml` | Infrastructure Operations (proposed) |
| PostgreSQL via `DATABASE_URL` (the code comments mention Supabase) | 6, inventory | Hosting provider **not verified**; BAA/DPA **not verified** | Compliance Officer with Legal; configuration: AI Engineering |

## 2. The five items in the briefing (section 3)

| Briefing item | Status in this repository | Evidence | Technical owner | Business owner (proposed) | Data it would touch | Main risk (from the briefing) | Provider and control owner |
|---|---|---|---|---|---|---|---|
| Clinical documentation assistant (SOAP note from the physician-patient conversation) | **not implemented** | No code or route for notes, SOAP or conversations | Freily Rodriguez, AI Engineering (proposed) | Chief Medical Officer / Clinical Director | Conversation audio or text, the draft note: PHI by definition | Leakage outside the physician's review flow | Model provider: BAA **not verified**; owner Compliance Officer with Legal |
| Automated referral workflow | **not implemented** (only an incident category named `referral_issue` exists) | `services/api/models.py`, `mcps/company-tools/tools/incidents.py` | Freily Rodriguez, AI Engineering (proposed) | Head of Patient Coordination | Referral, patient history, patient contact details | Excessive agency: notifying or sharing history without human validation | Notification channel provider: none chosen. Model provider: **not verified** |
| RAG over clinical protocols | **partially implemented**: RAG exists, but over four administrative policies (appointments, insurance, new-patient checklist, referrals), not clinical protocols | `docs/company-knowledge-base/`; the RAG code itself is **not verified** | Freily Rodriguez, AI Engineering (proposed) | Chief Medical Officer for clinical content; Head of Patient Coordination for administrative content | Policy documents; staff questions | Indirect prompt injection from a tampered or outdated document | Same as component 2 |
| Compliance agent (what is permissible under HIPAA / UK GDPR) | **partially implemented**: the chat agent id is `compliance_assistant` and it answers from the knowledge base. The four knowledge base documents are administrative; the only HIPAA / UK GDPR mention is one sentence in the new-patient checklist about which consent form to use, so the agent has no breach, notification or patient-rights policy to cite. Whether answers cite the actual policy is **not verified** (prompt and RAG code are restricted) | `services/api/chat/models.py`, `services/api/agent/` | Freily Rodriguez, AI Engineering (proposed) | Compliance Officer | Staff questions; policy documents | Regulatory hallucination: inventing a rule | Model provider: BAA/DPA **not verified** |
| Access audit log system (who accessed which record, when) | **not implemented**. Related but different: the incident status audit (`incident_audit`) and the memory audit log. Neither records record access | `services/api/incident_audit.py`, `services/api/agent/memory/audit.py` | Freily Rodriguez, AI Engineering (proposed) | Compliance Officer | Access metadata only (the log must not hold the clinical content) | The log itself becoming a copy of PHI | Storage: Infrastructure Operations (proposed) |

## 3. Out of the briefing's five but present in the repo

- **Reporting and telemetry dashboards** (`/reporting/*`, `/telemetry/*`): no model is involved in the code I read. Included only because the briefing lists a clinical KPI dashboard; it is outside this inventory's AI scope.
- **Supplier directory, inventory and incident manager**: ordinary CRUD, no model. They matter here because the MCP server exposes incidents and inventory to the agent.
