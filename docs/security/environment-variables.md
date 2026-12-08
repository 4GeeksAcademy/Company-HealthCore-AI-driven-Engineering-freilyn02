# Environment variables

Every variable read by the code I could verify. Values are placeholders: never put real secrets in
this file, in an `.env.example` or in git. Real values live in `.env` / `.env.local` (git-ignored) or
in the deployment's secret store.

**Not verified:** the two existing `.env.example` files (`services/api/.env.example` and
`mcps/company-tools/.env.example`) are excluded by the organization's content policy, so this list
is not merged into them, and the variables read inside `data/pipelines/` (LLM gateway and key,
vector database, RFP pipeline settings) are not covered. Compare this list with those files by hand.

## API service (`services/api`)

| Variable | Required | Placeholder / default | Read in |
|---|---|---|---|
| `SECRET_KEY` | yes (the app refuses to start without it) | `<random-64-char-secret>` | `app/core/security.py` |
| `ALGORITHM` | no | `HS256` | `app/core/security.py` |
| `ACCESS_TOKEN_EXPIRE_MINUTES` | no | `30` | `app/core/security.py` |
| `DATABASE_URL` | yes | `postgresql://<user>:<password>@<host>:5432/<db>` | `database.py`, `dlq_models.py` |
| `REDIS_URL` | yes | `redis://<host>:6379/0` | `celery_app.py`, `agent/memory/store.py` |
| `SUPPLIER_DB_FILE` | no | `db.json` | `database.py` |
| `AGENT_TRACE_DIR` | no | `data/eval/traces` (metadata-only traces) | `agent/tracing.py` |
| `AGENT_MEMORY_BACKEND` | no | `redis` (`memory` for tests) | `agent/memory/runtime.py` |
| `MEMORY_REDIS_URL` | no | `redis://<host>:6379/1` | `agent/memory/store.py` |
| `RFP_APPROVERS` | yes for RFP approvals | mapping of user to department approver (format defined in `data/pipelines`, not verified) | named in `routers/rfp.py` |

### Agent to MCP server (`services/api/agent/mcp_client.py`)

| Variable | Placeholder / default |
|---|---|
| `MCP_SERVER_URL` | `http://localhost:8001/mcp` |
| `MCP_ACCESS_TOKEN` | `<static-dev-token>` (local development only) |
| `MCP_TOKEN_URL` | `https://<issuer>/oauth/token` |
| `MCP_CLIENT_ID` | `<client-id>` |
| `MCP_CLIENT_SECRET` | `<client-secret>` |
| `MCP_AUDIENCE` | `<mcp-resource-url>` |
| `MCP_SCOPE` | `incidents:read inventory:read` |
| `MCP_TIMEOUT_SECONDS` | `8.0` |
| `AGENT_TOOL_TIMEOUT_SECONDS` | `8.0` (fallback for `MCP_TIMEOUT_SECONDS`) |

### Rate limits (`services/api/app/core/rate_limit.py`)

Per user, per window. `0` disables a limit. In-process counters: with several workers each one
enforces its own window.

| Variable | Default | Route |
|---|---|---|
| `RATE_LIMIT_WINDOW_SECONDS` | `60` | all |
| `RATE_LIMIT_AGENT_PER_WINDOW` | `20` | `POST /agent/query` |
| `RATE_LIMIT_KNOWLEDGE_PER_WINDOW` | `20` | `POST /knowledge/query` |
| `RATE_LIMIT_RFP_UPLOAD_PER_WINDOW` | `5` | `POST /rfp/tickets` |
| `RATE_LIMIT_RFP_GENERATE_PER_WINDOW` | `5` | `POST /rfp/tickets/{id}/generate` |
| `RATE_LIMIT_CHAT_PER_WINDOW` | `30` | WebSocket chat messages and interrupts |

## MCP server (`mcps/company-tools/config.py`)

| Variable | Placeholder / default |
|---|---|
| `OIDC_ISSUER` | `https://<tenant>.example.invalid/` (required) |
| `MCP_RESOURCE_URL` | `http://localhost:8001/mcp` |
| `MCP_AUDIENCE` | `<expected-aud-claim>` (defaults to `MCP_RESOURCE_URL`) |
| `MCP_ENFORCE_SCOPES` | `true` |
| `MCP_ENABLE_INCIDENT_WRITES` | `false` (operator switch for `create`/`update`; not a human confirmation) |
| `MCP_HOST` | `0.0.0.0` |
| `MCP_PORT` | `8001` |
| `MCP_UPSTREAM_TIMEOUT_SECONDS` | `4.0` |
| `INCIDENT_API_BASE_URL` | `http://localhost:8000` |
| `INVENTORY_API_BASE_URL` | same as `INCIDENT_API_BASE_URL` |
| `AGENT_SERVICE_EMAIL` | `<service-account-email>` |
| `AGENT_SERVICE_PASSWORD` | `<service-account-password>` |

## Scripts and tests

| Variable | Placeholder / default | Read in |
|---|---|---|
| `TARGET_DATE` | `YYYY-MM-DD` (optional override) | `scripts/nightly_export.py` |
| `RUN_LIVE_EVALS` | `1` to run the live evaluation (needs Qdrant and model credentials) | `tests/pipelines/test_agent_grounded_live.py` |

## Backoffice (`uis/backoffice`)

| Variable | Placeholder |
|---|---|
| `NEXT_PUBLIC_API_URL` | `http://localhost:8000` |
| `NEXT_PUBLIC_INVENTORY_API_URL` | `http://localhost:8000` (falls back to the API URL when unset) |
| `NEXT_PUBLIC_TELEMETRY_ENDPOINT` | `http://localhost:8000/telemetry/events` |

These are public (embedded in the browser bundle): never put a secret in a `NEXT_PUBLIC_*` variable.
A `uis/backoffice/.env.example` could not be created: that path is excluded by the content policy.

## Compose (`docker-compose.yml`)

`REDIS_URL`, `QDRANT_URL` and `CELERY_BROKER_URL` are set inside the compose file for the containers.
