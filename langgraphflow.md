# SQL-AGENT: LangGraph Flow, Backend Wiring, Guardrails & Codebase Guide

> **Scope Note**: This document explains the **LangGraph agent workflows**, the **FastAPI backend (`backend/`)**, the **defense-in-depth guardrails (`utils/`, `scripts/`)**, and the **modified/new Python files** so you can maintain and extend the system independently. Frontend implementation details are intentionally omitted.

---

## Table of Contents

1. [What Changed in the LangGraph Flow & Architecture](#1-what-changed-in-the-langgraph-flow--architecture)
2. [LangGraph Workflows in Detail (Nodes, State & Edges)](#2-langgraph-workflows-in-detail-nodes-state--edges)
   - [2.1 Master Supervisor Graph (`agents/data_agent.py`)](#21-master-supervisor-graph-agentsdata_agentpy)
   - [2.2 Read-Only SQL Analyst Graph (`agents/sql_analyst.py`)](#22-read-only-sql-analyst-graph-agentssql_analystpy)
   - [2.3 Checkpointed HITL Database Operations Graph (`agents/database_operations.py`)](#23-checkpointed-hitl-database-operations-graph-agentsdatabase_operationspy)
   - [2.4 ETL Analyst Graph (`agents/etl_analyst.py`)](#24-etl-analyst-graph-agentsetl_analystpy)
3. [How Everything Is Connected (LangGraph ↔ FastAPI Backend ↔ Databases & Sandbox)](#3-how-everything-is-connected-langgraph--fastapi-backend--databases--sandbox)
   - [3.1 FastAPI Application Entry & Auth (`backend/main.py`, `backend/config.py`, `backend/dependencies/auth.py`)](#31-fastapi-application-entry--auth-backendmainpy-backendconfigpy-backenddependenciesauthpy)
   - [3.2 SQL Analytics Connection (`backend/api/v1/sql.py` → `backend/services/sql_service.py`)](#32-sql-analytics-connection-backendapiv1sqlpy--backendservicessql_servicepy)
   - [3.3 Two-Phase HITL Mutation Connection (`backend/api/v1/operations.py` → `backend/services/operation_draft_service.py`)](#33-two-phase-hitl-mutation-connection-backendapiv1operationspy--backendservicesoperation_draft_servicepy)
   - [3.4 ETL Pipeline Connection (`backend/api/v1/etl.py` → `backend/services/etl_job_service.py`)](#34-etl-pipeline-connection-backendapiv1etlpy--backendservicesetl_job_servicepy)
   - [3.5 Supporting Backend Routers & Services](#35-supporting-backend-routers--services)
4. [Guardrails Deep Dive: Every Layer & Function](#4-guardrails-deep-dive-every-layer--function)
   - [4.1 Layer 1 — Deterministic SQL AST Guard (`utils/sql_guard.py`)](#41-layer-1--deterministic-sql-ast-guard-utilssql_guardpy)
   - [4.2 Layer 2 — Semantic LLM SQL Safety Judge (`agents/sql_analyst.py`)](#42-layer-2--semantic-llm-sql-safety-judge-agentssql_analystpy)
   - [4.3 Layer 3 — AST Preview Compiler & Impact Analyzer (`utils/preview_compiler.py`, `utils/impact_analyzer.py`)](#43-layer-3--ast-preview-compiler--impact-analyzer-utilspreview_compilerpy-utilsimpact_analyzerpy)
   - [4.4 Layer 4 — Cryptographic Approval, State Chain & Crash Reconciler (`utils/canonical.py`, `utils/approval_service.py`)](#44-layer-4--cryptographic-approval-state-chain--crash-reconciler-utilscanonicalpy-utilsapproval_servicepy)
   - [4.5 Layer 5 — Fenced SERIALIZABLE Transaction Executor (`utils/transaction_executor.py`)](#45-layer-5--fenced-serializable-transaction-executor-utilstransaction_executorpy)
   - [4.6 Layer 6 — PostgreSQL 4-Role Isolation & Receipt Schema (`scripts/setup_postgres_roles.sql`, `scripts/setup_db_security.py`, `utils/database.py`)](#46-layer-6--postgresql-4-role-isolation--receipt-schema-scriptssetup_postgres_rolessql-scriptssetup_db_securitypy-utilsdatabasepy)
   - [4.7 Layer 7 — Redacted Audit Logging (`utils/audit_logger.py`)](#47-layer-7--redacted-audit-logging-utilsaudit_loggerpy)
   - [4.8 Layer 8 — Python AST Guard, SSRF Guard & Docker Sandbox (`utils/python_guard.py`, `utils/etl_tools.py`, `utils/sandbox_runner.py`, `sandbox/worker.py`)](#48-layer-8--python-ast-guard-ssrf-guard--docker-sandbox-utilspython_guardpy-utilsetl_toolspy-utilssandbox_runnerpy-sandboxworkerpy)
5. [File-by-File Code Change & Architecture Reference](#5-file-by-file-code-change--architecture-reference)
   - [5.1 Modified Files](#51-modified-files)
   - [5.2 New Files — Agents & Models](#52-new-files--agents--models)
   - [5.3 New Files — Guardrail, Governance & Execution Utilities](#53-new-files--guardrail-governance--execution-utilities)
   - [5.4 New Files — FastAPI Backend (`backend/`)](#54-new-files--fastapi-backend-backend)
   - [5.5 New Files — PostgreSQL Security Scripts & Tests](#55-new-files--postgresql-security-scripts--tests)
6. [How to Modify & Extend the Codebase in the Future](#6-how-to-modify--extend-the-codebase-in-the-future)

---

## 1. What Changed in the LangGraph Flow & Architecture

Originally, the project had a 2-route supervisor (`agents/data_agent.py`) that only classified requests into `"sql"` (read-only `sql_analyst`) or `"etl"` (`etl_analyst`), with `DatabaseUtil` reading a single set of `HOST`/`PORT`/`USER`/`PASSWORD`/`DATABASE` credentials.

The architecture has been expanded into a **4-route supervisor**, a **checkpointed Human-in-the-Loop (HITL) mutation workflow**, **deterministic AST impact analysis + cryptographic approval governance**, **PostgreSQL 4-role least-privilege isolation**, and a **FastAPI REST/SSE backend (`backend/`)**:

1. **4-Route Supervisor (`agents/data_agent.py` + `models/schema.py`)**:
   - `RouterSchema.answer` expanded from `Literal["sql", "etl"]` to `Literal["sql", "database_write", "etl", "clarify"]`, plus `clarification_question`.
   - `DataAgentSchema` gained `clarification_question` and `mutation_result`.
   - Added `db_ops_node` (invoking `database_operations_agent` with a fresh `thread_id` and handling LangGraph `__interrupt__`) and `clarify_node`.
2. **New Checkpointed HITL Mutation Sub-Graph (`agents/database_operations.py`)**:
   - Uses `SqliteSaver` (`data/langgraph_checkpoints.db` in SQLite WAL mode) so graphs pause at `langgraph.types.interrupt(...)` and survive process restarts before resuming via `Command(resume=...)`.
   - Enforces a strict pipeline: live schema/FK/trigger introspection → structured mutation planning (or pre-compiled plan pass-through) → `SQLGuard` AST validation → `PreviewCompiler` + `ImpactAnalyzer` side-effect & row-limit checks → `ApprovalService` HMAC-chained `PENDING` persistence → `interrupt()` → authoritative `ApprovalRecord` verification → `TransactionExecutor` (`SERIALIZABLE` + advisory lock + HMAC execution receipt).
3. **Upgraded `SQLGuard` (`utils/sql_guard.py`)**:
   - Previously `SELECT`-only; now supports `expected_operation` (`"SELECT"`, `"INSERT"`, `"UPDATE"`, `"DELETE"`, or `"MUTATION"`), returning a unified `SQLValidationResult` (`is_safe` and `is_valid` synced via Pydantic `@model_validator`).
   - Enforces named `%(param)s` placeholders, `RETURNING` clauses, conjunctive `WHERE` policies, no CTEs/`ON CONFLICT`/outer joins, and built-in `pg_proc` allowlist checks.
4. **Role-Separated PostgreSQL Connections (`utils/database.py`, `scripts/setup_postgres_roles.sql`)**:
   - Replaced single-user DB connections in `agents/sql_analyst.py` with `DatabaseUtil()` defaulting to `get_reader_connection()`.
   - Added 4 dedicated role factories (`get_reader_connection`, `get_writer_connection`, `get_deleter_connection`, `get_reconciler_connection`) and live metadata introspection (`get_mutation_metadata`, `execute_sql_structured`, `get_table_sample`, `lookup_fk_options`).
5. **FastAPI Backend Layer (`backend/`)**:
   - Exposes versioned endpoints (`/api/v1/...`) that wrap `sql_analyst` (sync + SSE streaming), `database_operations_agent` (two-phase draft/stage/approve/cancel), and `ETLTools` / `PythonGuard` / `ETLSandboxService` (background thread pool + SSE job streaming), backed by SQLite WAL stores in `data/governance.db`.

```mermaid
flowchart TD
    subgraph Entrypoints["Entrypoints (Non-Frontend)"]
        FastAPI["FastAPI Server (backend/main.py -> /api/v1/*)"]
        CLI["CLI / Direct Import (main.py)"]
    end

    FastAPI -->|SQL queries| SQLSvc["SQLAnalyticsService"]
    FastAPI -->|Mutations 2-phase| DraftSvc["OperationDraftService"]
    FastAPI -->|ETL async jobs| ETLSvc["ETLJobService"]

    CLI --> DataAgent

    subgraph Supervisor["Master Data Agent (agents/data_agent.py)"]
        DataAgent["router_node (RouterSchema)"]
        DataAgent -->|sql| SQLNode["sql_node"]
        DataAgent -->|database_write| DBOpsNode["db_ops_node"]
        DataAgent -->|etl| ETLNode["etl_node"]
        DataAgent -->|clarify| ClarifyNode["clarify_node"]
    end

    SQLSvc -->|invoke / stream| SQLAgent["sql_analyst (agents/sql_analyst.py)"]
    SQLNode --> SQLAgent

    DraftSvc -->|stage & Command resume| DBOpsAgent["database_operations_agent (agents/database_operations.py)"]
    DBOpsNode --> DBOpsAgent

    ETLNode --> ETLAgent["etl_analyst (agents/etl_analyst.py)"]
    ETLAgent --> ETLTools["ETLTools + PythonGuard + SandboxRunner"]
    ETLSvc --> ETLTools

    SQLAgent --> PGRead[("PostgreSQL: sql_agent_reader")]
    DBOpsAgent --> PGWrite[("PostgreSQL: writer / deleter / reconciler + governance schema")]
    DBOpsAgent --> GovDB[("SQLite WAL: data/governance.db & data/langgraph_checkpoints.db")]
    ETLTools --> Docker[("Docker Sandbox: --network none, --read-only")]
```

---

## 2. LangGraph Workflows in Detail (Nodes, State & Edges)

### 2.1 Master Supervisor Graph (`agents/data_agent.py`)

**State & Output Models** (`models/schema.py`):
- `RouterSchema`:
  - `answer`: `Literal["sql", "database_write", "etl", "clarify"]`
  - `comments`: `str`
  - `clarification_question`: `str` (populated when `answer == "clarify"`)
- `DataAgentSchema`:
  - `messages`: `Annotated[List[Any], add]`
  - `route_response`: `str`
  - `clarification_question`: `str`
  - `mutation_result`: `Optional[dict[str, Any]]`

**Nodes & Routing**:
- `llm = pick_llm("low")`, `llm_router = llm.with_structured_output(RouterSchema)`
- `router_node(state)`: Reads `state.messages[-1].content`, classifies intent via `llm_router.invoke(router_prompt)`, returns `{"route_response": ..., "clarification_question": ...}`.
- `route_edge(state)`: Maps `route_response`:
  - `"sql"` → `"sql_node"`
  - `"database_write"` → `"db_ops_node"`
  - `"etl"` → `"etl_node"`
  - `"clarify"` → `"clarify_node"`
  - Anything else raises `ValueError`.
- `sql_node(state)`: Initializes `AgentSchema`-shaped dict and calls `sql_analyst.invoke(input_schema)`. Appends result dict into `messages`.
- `db_ops_node(state)`: Generates a fresh `thread_id = str(uuid.uuid4())`, invokes `database_operations_agent.invoke({"user_question": message, "thread_id": thread_id}, config={"configurable": {"thread_id": thread_id}})`:
  - If `"__interrupt__"` is in `result`, extracts `result["__interrupt__"][0].value` and returns `mutation_result={"status": "PENDING_APPROVAL", "thread_id": thread_id, "interrupt": payload}` plus a summary `AIMessage`.
  - Otherwise returns `mutation_result=result` and `final_answer` as `AIMessage`.
- `etl_node(state)`: Invokes `etl_analyst.invoke({"messages": [HumanMessage(content=message)]})`.
- `clarify_node(state)`: Returns `state.clarification_question` (or a default disambiguation prompt) as `AIMessage`.

All 4 leaf nodes connect directly to `END`. Compiled export: `data_agent = data_agent_graph.compile()`.

---

### 2.2 Read-Only SQL Analyst Graph (`agents/sql_analyst.py`)

**State Model** (`models/schema.py` → `AgentSchema`):
- `messages`, `user_question`, `curated_ques`, `prompt_query_context`, `generated_sql_query`, `sql_guard_passed`, `sql_guard_reason`, `normalized_sql`, `is_safe` (`"Yes" | "No"`), `comments`, `sql_query_execution_result`, `final_answer`.

**Graph Topology**:
`START` → `curate_ques` → `prompt_query_context` → `generate_sql` → `deterministic_sql_guard` → conditional `route_after_deterministic_guard`:
- if `state.sql_guard_passed` is `True` → `is_safe_sql` → conditional `route_after_llm_judge`:
  - if `state.is_safe == "Yes"` → `execute_sql` → `represent_final_answer` → `END`
  - else → `canceled_sql` → `END`
- else → `canceled_sql` → `END`

**Node Functions**:
- `_clean_llm_text(response)`: Normalizes string/list/dict LLM content blocks and strips markdown ```` ``` ```` fences.
- `curate_ques(state)`: Uses `pick_llm("low")` to rewrite `state.user_question` into a clear, SQL-ready question (`curated_ques`).
- `prompt_query_context(state)`: Instantiates `DatabaseUtil()` (uses `sql_agent_reader`), calls `obj.schema_details("public")` (tables, columns, types, 5 sample rows per table), and builds the SQL generation prompt enforcing `LIMIT 10` unless specified.
- `generate_sql(state)`: Calls `pick_llm("medium").invoke(state.prompt_query_context)` and cleans output into `generated_sql_query`.
- `deterministic_sql_guard(state)`: Calls `SQLGuard().validate(generated_sql)` (defaults to `expected_operation="SELECT"`). On pass, stores `sql_guard_passed=True`, `normalized_sql`, and overwrites `generated_sql_query` with `result.normalized_sql` so downstream nodes only see the `sqlglot`-normalized AST output.
- `is_safe_sql(state)`: Uses `pick_llm("medium").with_structured_output(JudgeSchema)` as a secondary semantic security review.
- `execute_sql(state)`: Defense-in-depth runtime assertions (`sql_guard_passed` must be `True`, `is_safe == "Yes"`, non-empty SQL), then runs `DatabaseUtil().execute_sql(sql_query)` inside a `SET TRANSACTION READ ONLY;` PostgreSQL transaction.
- `represent_final_answer(state)`: Uses `pick_llm("low")` to format `sql_query_execution_result` into `final_answer`.
- `canceled_sql(state)`: Returns an explanatory refusal message in `final_answer` and `messages`.

Compiled export: `sql_analyst = sql_agent_graph.compile()`.

---

### 2.3 Checkpointed HITL Database Operations Graph (`agents/database_operations.py`)

This is the centerpiece new LangGraph workflow for controlled `INSERT`, `UPDATE`, and `DELETE` mutations.

```mermaid
flowchart TD
    START([START]) --> Introspect["introspect_schema_node<br/>(DatabaseUtil.get_mutation_metadata)"]
    Introspect --> Plan["plan_operation_node<br/>(Skip if state.plan set, else LLM MutationPlannerOutput)"]
    Plan -->|needs_clarification or plan is None| END([END])
    Plan -->|plan ready| Validate["validate_sql_node<br/>(SQLGuard.validate + target_table check)"]
    Validate -->|state.error| END
    Validate -->|valid| Impact["analyze_impact_node<br/>(ImpactAnalyzer + PreviewCompiler)"]
    Impact -->|state.error| END
    Impact -->|safe & within row limit| CreateApp["create_approval_node<br/>(ApprovalService.create_approval_request)"]
    CreateApp --> HITL["human_approval_node<br/>(langgraph.types.interrupt)"]
    HITL -.->|"Paused in data/langgraph_checkpoints.db<br/>Resumed via Command(resume=...)"| VerifyExec["verify_and_execute_node<br/>(ApprovalService.get_approval + TransactionExecutor)"]
    VerifyExec --> END
```

**State Model** (`models/operation_schema.py` → `DatabaseOperationState`):
- Identity/Actor: `operation_id`, `thread_id`, `user_question`, `requested_by`, `auth_mode`
- Schema: `schema_context`, `schema_metadata`
- Planning: `needs_clarification`, `clarification_question`, `plan` (`DatabaseOperationPlan`)
- Guardrails & Preview: `validation_result` (`SQLValidationResult`), `impact_analysis` (`ImpactAnalysisResult`)
- Governance & Resume: `approval_id`, `plan_hash`, `approval_decision`, `execution_result` (`OperationExecutionResult`)
- Output: `final_answer`, `error`, `messages`

**Persistence & Dependency Injection**:
- `get_sqlite_checkpointer(db_path="data/langgraph_checkpoints.db")`: Opens SQLite with `check_same_thread=False`, enables `PRAGMA journal_mode=WAL;`, initializes `SqliteSaver(conn)` and calls `saver.setup()`.
- `build_database_operations_graph(*, checkpointer=None, approval_service=None, impact_analyzer=None, executor=None, db_util=None, llm=None)`: Factory accepting injectable mocks/test doubles; defaults to production instances and compiles `graph.compile(checkpointer=_checkpointer)`.
- `database_operations_agent = build_database_operations_graph()`: Module-level compiled graph used by `agents/data_agent.py` and `backend/services/operation_draft_service.py`.

**Node-by-Node Behavior**:
1. `introspect_schema_node(state)`: Assigns `operation_id` / `thread_id` if missing and calls `_db_util.get_mutation_metadata("public")` to fetch live columns, nullability/defaults, generated columns, PKs, unique constraints, FKs (and reverse `referenced_by`), enabled user-defined triggers, and `pg_proc` built-in metadata.
2. `plan_operation_node(state)`:
   - **Pre-compiled pass-through**: If `state.plan is not None` (used by FastAPI `OperationDraftService.stage_operation` where SQL is deterministically built from form fields), skips the LLM entirely and returns `{"needs_clarification": False, "plan": state.plan}`.
   - **LLM planning**: Otherwise calls `pick_llm("medium").with_structured_output(MutationPlannerOutput)` with strict PostgreSQL parameterization rules (`%(param)s`, `RETURNING`, conjunctive `WHERE`, `INNER JOIN` only, no PK/generated edits, no volatile functions, and mandatory clarification if required `NOT NULL` columns without defaults are omitted).
   - If `needs_clarification` or `plan is None`, logs `CLARIFICATION_REQUIRED` via `AuditLogger` and exits via `route_after_plan`.
3. `validate_sql_node(state)`: Runs `_sql_guard.validate(plan.sql, expected_operation=plan.operation_type, schema_metadata=state.schema_metadata, parameters=plan.parameters)`. Also verifies `validation.target_table == plan.target_table.lower()`. Failures log `GUARD_REJECTED` to `AuditLogger` and set `state.error` so `route_after_validation` terminates at `END`.
4. `analyze_impact_node(state)`: Calls `_impact.analyze(state.plan, state.validation_result, state.schema_metadata)`. If `impact.blocked_reasons` is non-empty or `impact.exceeds_row_limit` is `True`, logs `POLICY_BLOCKED` to `AuditLogger` and sets `state.error` so `route_after_impact` terminates at `END`.
5. `create_approval_node(state)`: **Separate node before `interrupt()`** (crucial for LangGraph replay safety!). Calls `_approval_svc.create_approval_request(...)` to persist the `PENDING` `ApprovalRecord` + 8-field `plan_hash` + initial `approval_state_events` row in `data/governance.db`, and logs `PENDING_APPROVAL` to `AuditLogger`. Because `create_approval_node` runs *before* `human_approval_node`, resuming from `interrupt()` replays `human_approval_node` without creating duplicate approval records.
6. `human_approval_node(state)`: Fetches the persisted `record = _approval_svc.get_approval(state.approval_id)` and calls `langgraph.types.interrupt({...})` with full review metadata (`approval_id`, `operation_id`, `plan_hash`, `normalized_sql`, redacted/plan parameters, `risk_level`, `affected_row_count`, `approved_max_rows`, `expires_at`, `before_after_diff`, `preview_records`, `proposed_insert_records`, `foreign_key_warnings`). On `Command(resume=payload)`, returns `{"approval_decision": resume_payload}`.
7. `verify_and_execute_node(state)`:
   - Never trusts a bare `approved=True` from the resume payload. Always queries `_approval_svc.get_approval(approval_id)`.
   - If `record.status == "REJECTED"` or `decision_dict.get("decision") == "REJECT"`, logs `REJECTED` (`CANCELLED_BY_HUMAN`) and returns an `OperationExecutionResult(status="REJECTED")`.
   - Otherwise calls `_executor.execute_operation(...)` with `expected_plan_hash=state.plan_hash or record.plan_hash` and `snapshot_fingerprint=state.impact_analysis.snapshot_fingerprint`.

---

### 2.4 ETL Analyst Graph (`agents/etl_analyst.py`)

Unchanged core ReAct loop that orchestrates two LangChain `@tool` functions:
- **State Model**: `ETLAgentSchema` (`messages: Annotated[List[Any], add]`).
- **Nodes & Edges**: `START` → `llm_node` (`pick_llm("medium").bind_tools([extract_load_tool, transform_load_tool])`) → `is_tool_call` conditional edge → if `tool_calls` present → `tool_node` → loops back to `llm_node`; otherwise → `END`.
- **Tools**:
  - `extract_load_tool(url, output_folder, format="csv")` → calls `ETLTools().extract_load(...)`.
  - `transform_load_tool(input_file_path, output_folder, output_format, user_question)` → calls `ETLTools().transform_load_context(...)`, generates Pandas code via `pick_llm("low")`, and runs `ETLTools().execute_code(...)` (`PythonGuard` + Docker `SandboxRunner`).

---

## 3. How Everything Is Connected (LangGraph ↔ FastAPI Backend ↔ Databases & Sandbox)

The `backend/` package turns the LangGraph agents and guardrail utilities into a production-structured REST + Server-Sent Events (SSE) API without modifying the core agent security guarantees.

### 3.1 FastAPI Application Entry & Auth (`backend/main.py`, `backend/config.py`, `backend/dependencies/auth.py`)

- `backend/main.py` (`create_app()`):
  - Adds repository root (`ROOT_DIR`) to `sys.path` so `agents/`, `models/`, and `utils/` are directly importable.
  - Configures `CORSMiddleware` from `settings.frontend_origins` allowing `Authorization`, `Content-Type`, `X-CSRF-Token`, and `X-Actor-Id`.
  - Registers global exception handlers: `PermissionError` → HTTP `403 PERMISSION_DENIED`; `ValueError` → HTTP `400 BAD_REQUEST`.
  - Mounts `api_v1_router` under `settings.api_prefix` (`/api/v1`).
- `backend/config.py` (`Settings`, `get_settings()`):
  - Holds `auth_mode` (`AUTH_MODE`, default `"demo"`), `jwt_secret` (`API_JWT_SECRET`), `jwt_algorithm="HS256"`, `jwt_ttl_minutes=480`, `cookie_name="sql_agent_session"`, `csrf_cookie_name="sql_agent_csrf"`, `governance_db_path` (`data/governance.db`), `etl_workspace_root` (`raw_data`), and `default_schema` (`public`).
- `backend/dependencies/auth.py`:
  - `create_access_token` / `_decode_token`: Issues/verifies HS256 JWTs containing `sub` (`actor_id`) and `roles`. Rejects `"anonymous"`.
  - `get_current_actor`: Accepts `Authorization: Bearer ...` OR `sql_agent_session` HTTP-only cookie. When cookie auth is used on `POST`/`PUT`/`PATCH`/`DELETE`, enforces double-submit CSRF verification (`secrets.compare_digest(sql_agent_csrf, x_csrf_token)`). When `settings.auth_mode == "demo"` and no JWT is provided, falls back to `X-Actor-Id` (or `DEMO_ACTOR_ID`, default `"studio-operator"`) with demo roles.
  - `require_roles(*required_roles)`: FastAPI dependency checking `set(actor.roles) & set(required_roles)` (`db_reader`, `db_writer`, `db_approver`, `db_admin`).

### 3.2 SQL Analytics Connection (`backend/api/v1/sql.py` → `backend/services/sql_service.py`)

- **Endpoints**:
  - `POST /api/v1/sql/query` → `SQLAnalyticsService.run_query`
  - `POST /api/v1/sql/query/stream` → `EventSourceResponse` wrapping `SQLAnalyticsService.stream_query`
- **How it connects to `sql_analyst`**:
  1. `run_query` calls `sql_analyst.invoke({"user_question": req.question})`.
  2. `stream_query` iterates `sql_analyst.stream({"user_question": req.question}, stream_mode="updates")`, emitting an SSE `"step"` event per completed LangGraph node (`curate_ques`, `prompt_query_context`, `generate_sql`, `deterministic_sql_guard`, `is_safe_sql`, `execute_sql` / `canceled_sql`, `represent_final_answer`), accumulating state, and finally emitting a `"result"` SSE event.
  3. `_build_response` checks `sql_guard_passed` and `is_safe == "Yes"`. If approved, it runs `DatabaseUtil.execute_sql_structured(norm_sql, max_rows=1000)` to return JSON-safe `columns`, paginated `rows`, `total_rows`, `truncated`, `execution_time_ms`, and `_infer_chart_hint(...)` (`bar`, `line`, `pie`, or `none`).
  4. Records every `SUCCESS` or `REJECTED` run into `ExecutionHistoryService` (`execution_history` table in `data/governance.db`).

### 3.3 Two-Phase HITL Mutation Connection (`backend/api/v1/operations.py` → `backend/services/operation_draft_service.py`)

Instead of letting an LLM generate raw mutation SQL directly from a prompt and execute it blind, the FastAPI backend separates **Drafting** from **Staging & Checkpointed LangGraph Execution**:

- **Endpoints**:
  - `POST /api/v1/database/operations/draft` (`db_writer`, `db_admin`) → `create_draft`
  - `POST /api/v1/database/operations/stage` (`db_writer`, `db_admin`) → `stage_operation`
  - `GET /api/v1/database/operations/pending` → `ApprovalService.list_approvals`
  - `GET /api/v1/database/operations/{operation_id}/status` → `get_operation_status`
  - `POST /api/v1/database/operations/{operation_id}/approve` (`db_approver`, `db_admin`) → `approve_operation`
  - `POST /api/v1/database/operations/{operation_id}/cancel` (`db_writer`, `db_approver`, `db_admin`) → `cancel_operation`

- **How `OperationDraftService` connects to `database_operations_agent`**:
  1. **Phase 1 — `create_draft(req, actor)`**:
     - Introspects live PostgreSQL metadata (`db_util.get_mutation_metadata("public")`).
     - Uses `pick_llm("medium").with_structured_output(_DraftLLMOutput)` strictly to parse `target_table`, parameterized `where_sql` + `where_params`, `requested_fields`, and `proposed_values`—executing nothing.
     - For `UPDATE`/`DELETE`, runs a read-only `SELECT * ... WHERE ... LIMIT 101` via `db_util.get_connection()` to load `existing_records` (or asks for clarification if empty).
     - Resolves FK dropdown options via `SchemaService.lookup_fk_options(...)` and saves the draft in SQLite `operation_drafts`.
  2. **Phase 2 — `stage_operation(req, actor)`**:
     - Loads the draft and calls `_compile_plan(draft, req, schema_metadata)`, which **deterministically** builds a parameterized `DatabaseOperationPlan` (`INSERT INTO ... VALUES (%(p_0)s) RETURNING ...`, `UPDATE ... SET ... WHERE ... RETURNING ...`, or `DELETE FROM ... WHERE ... RETURNING ...`) from validated form fields and PK selections—never calling an LLM during staging.
     - Invokes `database_operations_agent.invoke({"operation_id": ..., "thread_id": ..., "user_question": ..., "requested_by": actor.actor_id, "auth_mode": actor.auth_mode, "plan": compiled_plan}, config={"configurable": {"thread_id": thread_id}})`.
     - Because `state.plan` is pre-populated, `plan_operation_node` passes it straight through to `validate_sql_node` → `analyze_impact_node` → `create_approval_node` → `human_approval_node` (`interrupt()`).
     - If `__interrupt__` is returned, persists `(operation_id, thread_id, approval_id, preview_json)` in SQLite `operation_sessions` and returns `OperationPreviewResponse(status="PENDING_APPROVAL", ...)`. If blocked by `SQLGuard` or `ImpactAnalyzer`, returns `status="BLOCKED"`.
  3. **Phase 3 — `approve_operation(...)` / `cancel_operation(...)`**:
     - Verifies `rec.operation_id == operation_id` and `rec.plan_hash == plan_hash`.
     - Calls `ApprovalService.approve_request(...)` (or `reject_request(...)`) to cryptographically sign and persist the decision in `data/governance.db`.
     - Resumes the checkpointed LangGraph thread:
       `database_operations_agent.invoke(Command(resume={"approval_id": approval_id, "decision": "APPROVE" | "REJECT", "actor_id": actor.actor_id}), config={"configurable": {"thread_id": sess["thread_id"]}})`.
     - `verify_and_execute_node` runs, records history in `ExecutionHistoryService`, and returns `OperationExecutionResponse`.

### 3.4 ETL Pipeline Connection (`backend/api/v1/etl.py` → `backend/services/etl_job_service.py`)

- **Endpoints**:
  - `POST /api/v1/etl/extract` → `start_extract_job`
  - `POST /api/v1/etl/transform` → `start_transform_job`
  - `GET /api/v1/etl/datasets`, `GET /api/v1/etl/datasets/{dataset_id}/preview`, `GET /api/v1/etl/datasets/{dataset_id}/download`
  - `GET /api/v1/etl/jobs/{job_id}/status`, `GET /api/v1/etl/jobs/{job_id}/stream` (SSE polling job state every `0.5s`)
- **How `ETLJobService` executes jobs**:
  - Uses a `ThreadPoolExecutor(max_workers=2)` (`_EXECUTOR`) and persists opaque dataset IDs (`etl_datasets`) and step-by-step job state (`etl_jobs`) in `data/governance.db` (clients never send arbitrary filesystem paths).
  - **Extract**: Calls `validate_public_http_url(req.url)` (SSRF protection) → submits `_run_extract_job` → runs `ETLTools.extract_load(...)` → registers dataset → logs to `ExecutionHistoryService`.
  - **Transform**: Loads safe path via `_resolve_safe_path` → submits `_run_transform_job` → generates Pandas code with `pick_llm("low")` and `ETLTools.transform_load_context(...)` → validates code with `PythonGuard().validate(...)` → runs `ETLSandboxService.execute_pandas_code(...)` inside Docker → registers output dataset → logs to `ExecutionHistoryService`.

### 3.5 Supporting Backend Routers & Services

- `backend/api/v1/auth.py`: `/auth/login`, `/auth/logout`, `/auth/me` (issues JWT + CSRF cookies).
- `backend/api/v1/health.py`: `GET /api/v1/health` (probes PostgreSQL reader role, `data/governance.db`, and `docker info`).
- `backend/api/v1/schema.py` + `backend/services/schema_service.py`: `/schema`, `/schema/tables`, `/schema/tables/{table_name}`, `/schema/tables/{table_name}/lookup` (backed by `DatabaseUtil.list_schemas`, `get_mutation_metadata`, `get_table_sample`, `lookup_fk_options`).
- `backend/api/v1/history_audit.py` + `backend/services/history_service.py`: `/history` (`ExecutionHistoryService.list_history`) and `/audit` (`AuditLogger.list_recent_events`).
- `backend/api/v1/dashboard.py`: `GET /api/v1/dashboard/summary` (aggregates `ExecutionHistoryService.get_dashboard_metrics` + `ApprovalService.list_approvals`).

---

## 4. Guardrails Deep Dive: Every Layer & Function

### 4.1 Layer 1 — Deterministic SQL AST Guard (`utils/sql_guard.py`)

Every SQL statement (read-only or mutation) must pass `SQLGuard.validate(query, expected_operation="SELECT", schema_metadata=None, parameters=None)` which uses `sqlglot` (`read="postgres"`):

| Function / Method | What It Enforces |
| :--- | :--- |
| `SQLGuard.validate(...)` | Entry point. Rejects empty SQL, rejects positional `%s` via `_has_bare_percent_s`, parses with `sqlglot.parse(query, read="postgres")`, requires **exactly 1 statement** (blocks stacked `;` injection). Dispatches `SELECT`, `INSERT`, `UPDATE`, or `DELETE` against `expected_operation`. Walks the entire AST (`statement.walk()`) to forbid nested mutations (`MUTATION_TYPES`) and `FORBIDDEN_EXPRESSIONS` (`Create`, `Drop`, `Alter`, `TruncateTable`, `Command`, `Transaction`, `Commit`, `Rollback`, `Grant`, `Merge`, `Set`, `Lock`, `Copy`). Rejects forbidden schemas (`governance`, `pg_catalog`, `information_schema`, `pg_temp`) and non-`public` tables in mutations. Normalizes SQL via `statement.sql(dialect="postgres")`. |
| `_validate_functions(statement, operation, schema_metadata)` | Blocks schema-qualified/dotted calls (`exp.Dot` over `Func`/`Anonymous`, e.g., `governance.record_execution_receipt(...)`). Blocks `FORBIDDEN_FUNCTION_NAMES` (`pg_sleep`, `pg_read_file`, `dblink`, `lo_import`, `set_config`, `pg_terminate_backend`, `random`, `now`, `nextval`, `gen_random_uuid`, etc.). For mutations, rejects `exp.Anonymous` UDFs, enforces `ALLOWED_MUTATION_BUILTIN_FUNCS`, and when live `pg_proc_builtins` metadata is supplied, verifies `pronamespace == 'pg_catalog'`, `provolatile != 'v'`, and `not prosecdef` (no `SECURITY DEFINER`). |
| `_collect_cte_names(statement)` | Rejects all CTEs (`WITH` clauses) in v1 mutations to prevent hidden sub-mutations. |
| `get_target_table(statement)` | Extracts target table from `Insert`/`Update`/`Delete` and checks against `effective_allowed_tables` (live `schema_metadata["tables"]` or `ALLOWED_TABLES`: `users`, `rides`, `payments`, `ratings`, `vehicles`). |
| `_validate_joins_no_outer(statement)` | Blocks `LEFT`, `RIGHT`, `FULL`, `OUTER`, `CROSS`, and `NATURAL` joins in mutations, and requires explicit `ON` (or `USING`) on every `JOIN`. |
| `_extract_placeholder_names(statement)` & `_has_bare_percent_s(sql_text)` | Enforces named `%(param)s` psycopg2 placeholders (`[A-Za-z_][A-Za-z0-9_]*`), forbids positional `%s`, and verifies exact equality between SQL placeholder names and `parameters.keys()`. |
| `_is_allowed_value_expr(expr, allow_column_math)` | Ensures `INSERT VALUES` only accept named `%(param)s` placeholders or `NULL` (with optional `CAST`). For `UPDATE SET`, also permits safe column arithmetic (`+`, `-`, `*`, `/`, `ROUND`, `ABS`, `COALESCE`) and forbids modifying PKs or generated columns. |
| `_validate_restrictive_where(where_expr, target_table, table_aliases)` | Enforces mandatory `WHERE` on `UPDATE`/`DELETE`. Rejects constant-only predicates (`1=1`), rejects `OR` anywhere in the predicate, rejects self-comparisons (`col = col`), rejects subquery `IN (SELECT ...)`, bounds `IN (...)` list size to `_get_max_affected_rows()` (env `MAX_AFFECTED_ROWS`, default `100`, hard-capped at `500`), requires all filter values to use `%(param)s` (or `IS NULL` / `IS NOT NULL`), requires referencing at least one target-table column, and requires at least one non-join filter predicate. |
| Mutation-specific AST rules inside `validate()` | Requires `RETURNING` on every `INSERT`/`UPDATE`/`DELETE`. Blocks `ON CONFLICT` (`UPSERT`). Requires explicit target column list on `INSERT` (no duplicates, no unknown/generated columns). Blocks `SELECT *` inside `INSERT ... SELECT` and checks column count alignment. |

---

### 4.2 Layer 2 — Semantic LLM SQL Safety Judge (`agents/sql_analyst.py`)

- `is_safe_sql(state)`: Runs *only after* `deterministic_sql_guard` passes. Uses `pick_llm("medium").with_structured_output(JudgeSchema)` to inspect the normalized `SELECT` query for semantic safety issues, returning `is_safe` (`"Yes" | "No"`) and `comments`. `execute_sql` will raise `RuntimeError` if either `sql_guard_passed` is `False` or `is_safe != "Yes"`.

---

### 4.3 Layer 3 — AST Preview Compiler & Impact Analyzer (`utils/preview_compiler.py`, `utils/impact_analyzer.py`)

Mutations never execute LLM-written "preview SQL". Instead, `PreviewCompiler` deterministically compiles read-only `SELECT` queries straight from the validated `sqlglot` AST, and `ImpactAnalyzer` runs them on a **read-only connection** (`SET TRANSACTION READ ONLY; SET LOCAL statement_timeout = '10s'; SET LOCAL search_path = pg_catalog, public;`):

| File & Function | What It Does |
| :--- | :--- |
| `PreviewCompiler.compile(...)` (`utils/preview_compiler.py`) | Parses `normalized_sql` and emits `CompiledPreviewPlan`:<br>• For `UPDATE`/`DELETE`: `bounded_count_sql` (`SELECT COUNT(*) FROM (SELECT DISTINCT pk ... LIMIT max_rows + 1)`), `distinct_count_sql`, `duplicate_match_sql` (for `UPDATE ... FROM`: `GROUP BY target_pk HAVING COUNT(*) > 1 LIMIT 1` to catch ambiguous multi-row join updates), and `snapshot_sql` (projects `__pk_*`, `__before_*`, `__after_*` for `UPDATE`, and `__src_*` for joined source tables, ordered deterministically).<br>• For `INSERT VALUES`: extracts `proposed_insert_records` directly from AST + `parameters`.<br>• For `INSERT SELECT`: emits `projected_count_sql` and `projected_preview_sql` bounded by `max_rows + 1`. |
| `PreviewCompiler._collect_from_and_joins(...)` | Reconstructs the `FROM` + `JOIN` tree for `UPDATE ... FROM` and `DELETE ... USING` so preview counts and snapshots evaluate the exact same join graph as the mutation. |
| `PreviewCompiler._qualify_unqualified_columns(...)` | Clones AST expressions and qualifies bare columns with `target_alias` to prevent column ambiguity in `__after_*` projections. |
| `_check_side_effect_gates(...)` (`utils/impact_analyzer.py`) | Hard policy gate before DB preview: blocks mutations on tables with `enabled_triggers`, blocks deferrable/initially deferred FKs (`condeferrable`/`condeferred`), blocks `DELETE` when any child FK has `ON DELETE CASCADE / SET NULL / SET DEFAULT`, and blocks `UPDATE` when touching columns referenced by a child FK with `ON UPDATE CASCADE / SET NULL / SET DEFAULT`. |
| `ImpactAnalyzer.analyze(...)` | Runs `_check_side_effect_gates`, compiles preview plan via `PreviewCompiler.compile`, opens `get_reader_connection()`, and dispatches to `_analyze_update_or_delete` or `_analyze_insert`. |
| `ImpactAnalyzer._analyze_update_or_delete(...)` | 1) Checks `duplicate_match_sql` to reject ambiguous `UPDATE FROM`; 2) runs `bounded_count_sql` against `MAX_AFFECTED_ROWS`; 3) fetches `snapshot_sql` to build `before_after_diff` and `preview_records`; 4) for `DELETE`, queries referencing child tables (`referenced_by`) to detect blocking FK dependencies; 5) hashes rows into `snapshot_fingerprint = canonical_sha256(...)`; 6) computes `risk_level` via `_compute_risk_level`. |
| `ImpactAnalyzer._analyze_insert(...)` | Evaluates `INSERT VALUES` or `INSERT SELECT` counts, checks live PK and `UNIQUE` constraint conflicts (`existing_db_conflicts`), checks parent existence for every FK (`missing_fk_parents`), computes `snapshot_fingerprint`, and keeps `preview_records=[]` separate from `proposed_insert_records`. |
| `_compute_risk_level(...)` | Assigns `LOW`, `MEDIUM`, `HIGH`, or `CRITICAL` (any blocked/over-limit op is `CRITICAL`; `DELETE` > 0 rows or > 25 rows is `HIGH`; updates to `payments` or `amount`/`fare`/`surge_multiplier`/`payment_status` are `MEDIUM`/`HIGH`). |

---

### 4.4 Layer 4 — Cryptographic Approval, State Chain & Crash Reconciler (`utils/canonical.py`, `utils/approval_service.py`)

All mutation approvals live in `data/governance.db` (SQLite WAL, `approval_requests` + append-only `approval_state_events`), bound by canonical SHA-256 hashes and HMAC-SHA256 signatures:

| File & Function | What It Does |
| :--- | :--- |
| `canonicalize_value`, `canonical_json`, `canonical_sha256` (`utils/canonical.py`) | Typed canonical serializer distinguishing `bool`, `int`, `float`, `Decimal`, `str`, `bytes`, `datetime` (UTC vs naive), `date`, `time`, `UUID`, `dict`, `list`, `tuple`, while rejecting `NaN`/`Inf` and non-string keys. |
| `derive_advisory_lock_keys(idempotency_key)` | Maps a UUID `idempotency_key` deterministically to two signed 32-bit ints (`struct.unpack(">ii", sha256[:8])`) for `pg_advisory_xact_lock`. |
| `calculate_plan_hash(...)` (`utils/approval_service.py`) | Computes SHA-256 over all **8 execution-defining fields**: `schema_policy_version`, `operation_type`, `target_table`, `normalized_sql`, `parameters`, `snapshot_fingerprint`, `approved_max_rows`, `requested_by`. |
| `compute_approval_decision_mac(...)`, `compute_transition_event_mac(...)`, `compute_receipt_mac(...)` | HMAC-SHA256 signers using `APPROVAL_HMAC_SECRET` and `RECEIPT_HMAC_SECRET` (fail-closed when `ENFORCE_FOUR_EYES=true` and secrets are unset). |
| `ApprovalService.verify_transition_chain(conn, approval_id)` | Reads `approval_state_events` in `seq` order, validates `LEGAL_TRANSITIONS`, sequential `seq`, `previous_event_mac` linkage, `plan_hash` consistency, HMAC of every event, and verifies `approval_requests.status` and `idempotency_key` match the chain head. Raises `IntegrityViolationError` on tampering. |
| `ApprovalService.create_approval_request(...)` | Rejects anonymous requesters or blocked impact results, computes `approved_max_rows` and `plan_hash`, sets `expires_at` (`APPROVAL_TTL_SECONDS`, default `600s`), inserts `PENDING` record + `seq=1` transition event. |
| `ApprovalService._validate_actor_authorization(...)` | Rejects anonymous actors. When `ENFORCE_FOUR_EYES=true` on `DELETE` or `HIGH`/`CRITICAL` operations: forbids `actor_id == record.requested_by` (`SelfApprovalForbiddenError`) and requires `"db_approver"` or `"db_admin"` role. |
| `ApprovalService.approve_request(...)` / `reject_request(...)` | Verifies chain integrity, checks `PENDING` status and expiration (transitioning expired requests to `EXPIRED`), validates actor authorization, signs `approval_decision_mac`, appends `APPROVED`/`REJECTED` event, and updates `approval_requests`. |
| `ApprovalService.claim_execution(...)` | Atomically transitions `APPROVED → EXECUTING`: verifies transition chain, ensures zero prior execution events, verifies `decision == 'APPROVE'` and `_verify_decision_mac`, recomputes the 8-field `plan_hash`, re-checks four-eyes policy, checks expiry, generates a fresh `idempotency_key` and `lease_expires_at` (`EXECUTION_LEASE_SECONDS`, default `45s`), and updates `approval_requests` with `WHERE status = 'APPROVED' AND used_at IS NULL`. |
| `ApprovalService.verify_executing_claim(...)` | Called **after** acquiring the PostgreSQL advisory lock to ensure a concurrent reconciler has not already settled `FAILED`/`UNKNOWN` or expired the lease while waiting for the lock. |
| `ApprovalService.complete_execution_idempotent`, `fail_execution_idempotent`, `mark_unknown_execution` | Idempotent post-commit/post-rollback/ambiguous-commit transitions (`EXECUTING`/`UNKNOWN` → `EXECUTED` or `FAILED`, or `EXECUTING → UNKNOWN`) keyed on `idempotency_key` + `plan_hash`. |
| `ApprovalService.reconcile_executions(...)` | Non-autocommit, advisory-lock-fenced crash recovery for expired `EXECUTING` leases or `UNKNOWN` rows: connects as `sql_agent_reconciler`, calls `pg_try_advisory_xact_lock(hi, lo)`. If lock is busy, defers (or escalates to `UNKNOWN` past `EXECUTION_MAX_GRACE_SECONDS=180`). If lock acquired, holds PG txn **open** while calling `governance.check_execution_receipt(idempotency_key)`, verifies contents + HMAC via `_verify_receipt_contents`, settles SQLite to `EXECUTED` (receipt valid) or `FAILED` (receipt absent), logs to `AuditLogger`, and only then `pg_conn.commit()`s to release the lock. |

---

### 4.5 Layer 5 — Fenced SERIALIZABLE Transaction Executor (`utils/transaction_executor.py`)

`TransactionExecutor.execute_operation(...)` runs inside a strict 13-step boundary:
1. **Re-validate SQL**: Runs `SQLGuard().validate(...)` again at execution time.
2. **Re-check Side-Effect Gates**: Calls `_check_side_effect_gates(...)`.
3. **Claim Execution Lease**: Calls `approval_service.claim_execution(...)` (`APPROVED → EXECUTING`, returns `idempotency_key`).
4. **Role Selection**: Picks `get_writer_connection()` (`sql_agent_writer`) for `INSERT`/`UPDATE`, or `get_deleter_connection()` (`sql_agent_deleter`) for `DELETE`.
5. **Transaction Hardening**: Sets `autocommit = False`, `SET TRANSACTION ISOLATION LEVEL SERIALIZABLE;`, `SET LOCAL statement_timeout = '10s';`, `SET LOCAL lock_timeout = '3s';`, `SET LOCAL search_path = pg_catalog, public;` (excludes `pg_temp`).
6. **Advisory Lock Fence**: `SELECT pg_catalog.pg_advisory_xact_lock(%s, %s);` using `derive_advisory_lock_keys(idempotency_key)`.
7. **Post-Lock Claim Re-Verification**: Calls `approval_service.verify_executing_claim(...)` to defeat advisory-lock races with the reconciler.
8. **Snapshot Drift Detection**: Calls `_recompute_live_snapshot(...)` inside the `SERIALIZABLE` txn and compares `live_fp == claimed.snapshot_fingerprint`. Raises `ConcurrencyConflictError` if concurrent writes altered the target rows, source rows, or FK/unique state since human approval.
9. **Execute Parameterized DML**: `cur.execute(validation.normalized_sql, plan.parameters)`.
10. **Post-DML Row-Limit Gate**: Raises `RowLimitExceededError` (triggering `ROLLBACK`) if `cur.rowcount > max_rows` (`min(claimed.approved_max_rows, MAX_AFFECTED_ROWS)`).
11. **Collect `RETURNING` & Record PostgreSQL Receipt**: Fetches `RETURNING` rows, computes `receipt_mac = compute_receipt_mac(...)`, calls `SELECT governance.record_execution_receipt(...)` **inside the same PostgreSQL transaction**, and reads `pg_current_xact_id()`.
12. **Commit & Ambiguous Outcome Handling**: Sets `commit_attempted = True` right before `conn.commit()`. If an exception happens *during/after* `commit()`, calls `mark_unknown_execution(...)` and returns `status="UNKNOWN"` (never auto-retrying or falsely marking `FAILED`). If an exception happens *before* `commit()`, calls `conn.rollback()` and `fail_execution_idempotent(...)`.
13. **Post-Commit Settlement**: Calls `complete_execution_idempotent(...)` and logs `EXECUTED` via `AuditLogger`.

---

### 4.6 Layer 6 — PostgreSQL 4-Role Isolation & Receipt Schema (`scripts/setup_postgres_roles.sql`, `scripts/setup_db_security.py`, `utils/database.py`)

- **4 Least-Privilege PostgreSQL Roles** (all `NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT`, with `PUBLIC` revoked):
  1. `sql_agent_reader` (`DB_READ_*`): `SELECT` only on `public.users`, `vehicles`, `rides`, `payments`, `ratings`. No access to `governance`.
  2. `sql_agent_writer` (`DB_WRITE_*`): `SELECT`, `INSERT`, sequence `USAGE/SELECT`, and **column-level `UPDATE`** (explicitly excluding primary key columns!) on the 5 `public` tables; `EXECUTE` on `governance.record_execution_receipt`. Cannot `DELETE`.
  3. `sql_agent_deleter` (`DB_DELETE_*`): `SELECT` and `DELETE` only on the 5 `public` tables; `EXECUTE` on `governance.record_execution_receipt`. Cannot `INSERT` or `UPDATE`.
  4. `sql_agent_reconciler` (`DB_RECONCILE_*`): Zero access to `public` schema/tables/sequences; only `EXECUTE` on `governance.check_execution_receipt`.
- **`governance` Schema (`scripts/setup_postgres_roles.sql`)**:
  - `governance.execution_receipts` & `governance.receipt_secrets`: Direct table access is revoked from all 4 roles.
  - `governance.record_execution_receipt(...)`: `SECURITY DEFINER` PL/pgSQL function (`SET search_path = pg_catalog, governance, pg_temp`) that verifies `session_user` (`sql_agent_writer` for `INSERT`/`UPDATE`, `sql_agent_deleter` for `DELETE`), table allowlist, `COMMITTED` outcome, `pgcrypto` `public.hmac(...)` MAC against `governance.receipt_secrets`, and inserts the receipt + `pg_current_xact_id()`.
  - `governance.check_execution_receipt(UUID)`: `SECURITY DEFINER` SQL function runnable by `sql_agent_reconciler` to inspect receipts during recovery.
- **`scripts/setup_db_security.py`**: Identifier-safe Python runner using `psycopg2.sql.Identifier` and `psycopg2.sql.Literal` to apply `setup_postgres_roles.sql`, configure `ALTER DEFAULT PRIVILEGES` for `TABLE_OWNERS`, and set role passwords from `.env`.
- **`utils/database.py` (`DatabaseUtil`)**:
  - `get_reader_connection()`, `get_writer_connection()`, `get_deleter_connection()`, `get_reconciler_connection()` via `_resolve_role_config(prefix, fallback_to_legacy)` (also guards against Windows `%USER%` colliding with `os.getenv("USER")`).
  - `schema_details(schema_name)` and `get_mutation_metadata(schema_name)` (introspects columns, defaults, generated cols, PKs, unique constraints, FKs + `referenced_by`, enabled non-internal triggers, and `pg_catalog.pg_proc` metadata).
  - `execute_sql(query)` / `execute_sql_structured(query, max_rows)` (enforces `SET TRANSACTION READ ONLY;`, `statement_timeout = '10s'`, `idle_in_transaction_session_timeout = '15s'`).
  - `list_schemas()`, `get_table_sample(table_name)`, `lookup_fk_options(table_name)` (validates tables against `information_schema.tables` via `_validate_live_table` before quoting identifiers).

---

### 4.7 Layer 7 — Redacted Audit Logging (`utils/audit_logger.py`)

- `redact_parameters(params)`: Recursively masks keys matching `SENSITIVE_KEY_TOKENS` (`password`, `passwd`, `secret`, `token`, `api_key`, `apikey`, `mac`, `ssn`, `card`, `cvv`, `auth`) with `"***REDACTED***"` and truncates strings > 500 chars.
- `AuditLogger`: Persists immutable lifecycle events (`CLARIFICATION_REQUIRED`, `GUARD_REJECTED`, `POLICY_BLOCKED`, `PENDING_APPROVAL`, `REJECTED`, `EXECUTED`, `FAILED`, `UNKNOWN`, `RECONCILED_COMMITTED`, `RECONCILED_ROLLED_BACK`) into `mutation_audit_log` in `data/governance.db` via `BEGIN IMMEDIATE` transactions.

---

### 4.8 Layer 8 — Python AST Guard, SSRF Guard & Docker Sandbox (`utils/python_guard.py`, `utils/etl_tools.py`, `utils/sandbox_runner.py`, `sandbox/worker.py`)

- **SSRF Protection (`backend/services/etl_job_service.py` → `validate_public_http_url`)**: Enforces `http`/`https` only, resolves DNS via `socket.getaddrinfo`, and blocks loopback, private RFC1918, link-local, multicast, and reserved IP addresses before any ETL HTTP fetch.
- **Path Traversal Guard (`backend/services/etl_job_service.py` → `_resolve_safe_path`)**: Resolves paths and requires `candidate.is_relative_to(self.workspace_root)`.
- **Static Python AST Guard (`utils/python_guard.py` → `PythonGuard.validate`)**: Parses generated Pandas code with `ast.parse()` and walks via `ast.NodeVisitor`:
  - `visit_Import` / `visit_ImportFrom`: Blocks `FORBIDDEN_IMPORTS` (`os`, `subprocess`, `socket`, `shutil`, `sys`, `ctypes`, `pathlib`, `requests`, `urllib`, `http`, `ftplib`, `pickle`, `shelve`, `multiprocessing`, `threading`, `pty`, `posix`, `posixpath`, `builtins`, `importlib`).
  - `visit_Call`: Blocks `FORBIDDEN_CALLS` (`exec`, `eval`, `compile`, `__import__`, `breakpoint`, `globals`, `locals`).
- **Docker Container Isolation (`utils/etl_tools.py` → `ETLSandboxService`, `utils/sandbox_runner.py` → `SandboxRunner`, `sandbox/worker.py`)**:
  - `ETLSandboxService.execute_pandas_code`: Creates an isolated per-job directory (`raw_data/jobs/job_<uuid>/input`, `output`, `job.py`), copies only the input file, runs `SandboxRunner.run_job`, validates non-empty readable output (`_validate_output_file`), publishes to `output_folder`, and removes `job_dir` in `finally`.
  - `SandboxRunner.run_job`: Runs Docker with `--rm`, `--network none`, `--cpus=1.0`, `--memory=512m`, `--pids-limit=64`, `--read-only`, `--tmpfs /tmp:rw,noexec,nosuid,size=64m`, read-only input/script bind mounts, writable `/workspace/output`, and `60s` timeout.
  - `sandbox/worker.py`: Verifies `is_inside(..., BASE_DIR)` (`validate_paths`) for `/workspace/input`, `/workspace/output`, and `/workspace/job.py`, injecting only `INPUT_DIR` and `OUTPUT_DIR` into the script namespace.

---

## 5. File-by-File Code Change & Architecture Reference

### 5.1 Modified Files

| File | What Changed |
| :--- | :--- |
| `agents/data_agent.py` | Upgraded supervisor from 2 routes (`sql`, `etl`) to 4 routes (`sql`, `database_write`, `etl`, `clarify`). Added `db_ops_node` (invokes `database_operations_agent` with `thread_id`, handles `__interrupt__`), `clarify_node`, updated `router_node` prompt and `route_edge`. |
| `agents/sql_analyst.py` | Removed hardcoded `os.environ` `conn_details` dict in `execute_sql`; `prompt_query_context` and `execute_sql` now use `DatabaseUtil()` (which defaults to `get_reader_connection()`). |
| `models/schema.py` | Expanded `RouterSchema.answer` to `Literal["sql", "database_write", "etl", "clarify"]` and added `clarification_question`; added `clarification_question` and `mutation_result` to `DataAgentSchema`. |
| `utils/sql_guard.py` | Expanded from `SELECT`-only to full AST validation for `SELECT`, `INSERT`, `UPDATE`, and `DELETE`. Added `FORBIDDEN_EXPRESSIONS`, `FORBIDDEN_FUNCTION_NAMES`, `ALLOWED_MUTATION_BUILTIN_FUNCS`, `FORBIDDEN_SCHEMAS`, `_validate_functions` (with live `pg_proc` checks), `_extract_placeholder_names`, `_has_bare_percent_s`, `_is_allowed_value_expr`, `_validate_restrictive_where`, `_validate_joins_no_outer`, `_collect_cte_names`, and `get_target_table`. |
| `utils/database.py` | Added role-separated connection factories (`get_reader_connection`, `get_writer_connection`, `get_deleter_connection`, `get_reconciler_connection`, `_resolve_role_config`), `get_mutation_metadata` (constraints, triggers, `pg_proc`), `execute_sql_structured`, `list_schemas`, `get_table_sample`, `lookup_fk_options`, and `_validate_live_table`. |
| `utils/etl_tools.py` | Extended `ETLTools.extract_load` with `output_filename`, `method` (`GET`/`POST`), and `params` (query string or JSON body). |
| `pyproject.toml` / `uv.lock` | Added `langgraph-checkpoint-sqlite>=3.1.3`, `fastapi>=0.115.0`, `uvicorn[standard]>=0.32.0`, `sse-starlette>=2.1.0`, `pyjwt>=2.9.0`, `httpx>=0.27.0` (removed `streamlit`). |
| `.env.example` | Added role-separated PostgreSQL vars (`DB_READ_*`, `DB_WRITE_*`, `DB_DELETE_*`, `DB_RECONCILE_*`, `PG_ADMIN_*`, `TABLE_OWNERS`) and governance controls (`APPROVAL_HMAC_SECRET`, `RECEIPT_HMAC_SECRET`, `ENFORCE_FOUR_EYES`, `MAX_AFFECTED_ROWS`, `APPROVAL_TTL_SECONDS`, `EXECUTION_LEASE_SECONDS`, `EXECUTION_MAX_GRACE_SECONDS`). |

### 5.2 New Files — Agents & Models

| File | Purpose |
| :--- | :--- |
| `agents/database_operations.py` | Checkpointed HITL LangGraph workflow (`get_sqlite_checkpointer`, `build_database_operations_graph`, `database_operations_agent`) with 7 nodes (`introspect_schema`, `plan_operation`, `validate_sql`, `analyze_impact`, `create_approval`, `human_approval`, `verify_and_execute`). |
| `models/operation_schema.py` | Pydantic models for mutations: `DatabaseOperationPlan`, `MutationPlannerOutput`, `SQLValidationResult` (syncs `is_safe`/`is_valid`), `ImpactAnalysisResult`, `OperationExecutionResult`, `DatabaseOperationState`. |
| `models/approval_schema.py` | Pydantic models for governance: `ApprovalStatus`, `ApprovalRecord`, `ApprovalStateEvent`, `ApprovalDecision`, `AuditEvent`. |

### 5.3 New Files — Guardrail, Governance & Execution Utilities

| File | Purpose |
| :--- | :--- |
| `utils/preview_compiler.py` | `PreviewCompiler` + `CompiledPreviewPlan`: deterministically compiles bounded count, duplicate-match, snapshot, and `INSERT SELECT` projection queries from `sqlglot` ASTs. |
| `utils/impact_analyzer.py` | `ImpactAnalyzer`, `_check_side_effect_gates`, `_compute_risk_level`, `get_backend_max_affected_rows`: executes `PreviewCompiler` queries in read-only mode and enforces trigger/FK/row-limit gates. |
| `utils/canonical.py` | `canonicalize_value`, `canonical_json`, `canonical_sha256`, `derive_advisory_lock_keys` for collision-free hashing and advisory lock key derivation. |
| `utils/approval_service.py` | `ApprovalService`, `calculate_plan_hash`, `compute_approval_decision_mac`, `compute_transition_event_mac`, `compute_receipt_mac`, and `reconcile_executions` in `data/governance.db`. |
| `utils/transaction_executor.py` | `TransactionExecutor` and `_recompute_live_snapshot`: runs `SERIALIZABLE` fenced DML with snapshot drift checks, row-limit enforcement, PostgreSQL receipt recording, and explicit `UNKNOWN` commit-failure handling. |
| `utils/audit_logger.py` | `AuditLogger` and `redact_parameters`: durable redacted mutation audit log in `data/governance.db` (`mutation_audit_log`). |
| `utils/database_writer.py` | Thin compatibility re-exports of `get_reader_connection`, `get_writer_connection`, `get_deleter_connection`, `get_reconciler_connection`. |

### 5.4 New Files — FastAPI Backend (`backend/`)

| File | Purpose |
| :--- | :--- |
| `backend/main.py` | `create_app()`, `ROOT_DIR` path setup, CORS middleware, `PermissionError`/`ValueError` handlers, mounts `api_v1_router`. |
| `backend/config.py` | `Settings` & cached `get_settings()` (auth mode, JWT, cookie/CSRF names, `governance_db_path`, `etl_workspace_root`). |
| `backend/dependencies/auth.py` | `ActorContext`, JWT encode/decode, HTTP-only cookie + CSRF validation, `demo` fallback, `require_roles(...)`. |
| `backend/api/v1/router.py` | Combines all v1 routers (`health`, `auth`, `dashboard`, `schema`, `sql`, `operations`, `etl`, `history_audit`). |
| `backend/api/v1/auth.py` | `/auth/login`, `/auth/logout`, `/auth/me`. |
| `backend/api/v1/health.py` | `/health` probing PostgreSQL reader role, SQLite governance DB, and Docker daemon. |
| `backend/api/v1/dashboard.py` | `/dashboard/summary` combining metrics, recent history, and pending approvals. |
| `backend/api/v1/schema.py` | `/schema`, `/schema/tables`, `/schema/tables/{table_name}`, `/schema/tables/{table_name}/lookup`. |
| `backend/api/v1/sql.py` | `/sql/query` and `/sql/query/stream` (SSE). |
| `backend/api/v1/operations.py` | `/database/operations/{draft, stage, pending, {id}/status, {id}/approve, {id}/cancel}`. |
| `backend/api/v1/etl.py` | `/etl/{extract, transform, datasets, datasets/{id}/preview, datasets/{id}/download, jobs/{id}/status, jobs/{id}/stream}`. |
| `backend/api/v1/history_audit.py` | `/history` and `/audit`. |
| `backend/services/sql_service.py` | `SQLAnalyticsService` + `_infer_chart_hint` bridging `sql_analyst` and `execute_sql_structured`. |
| `backend/services/operation_draft_service.py` | `OperationDraftService` (`create_draft`, `_compile_plan`, `stage_operation`, `approve_operation`, `cancel_operation`) bridging REST to `database_operations_agent`. |
| `backend/services/etl_job_service.py` | `ETLJobService` + `validate_public_http_url` managing background ETL jobs and opaque dataset registry. |
| `backend/services/schema_service.py` | `SchemaService` shaping `DatabaseUtil` metadata into API responses. |
| `backend/services/history_service.py` | `ExecutionHistoryService` managing `execution_history` in `data/governance.db`. |
| `backend/schemas/*.py` | Pydantic request/response contracts (`audit.py`, `common.py`, `db_ops.py`, `etl.py`, `schema_explorer.py`, `sql_ops.py`). |

### 5.5 New Files — PostgreSQL Security Scripts & Tests

| File | Purpose |
| :--- | :--- |
| `scripts/setup_postgres_roles.sql` | Creates the 4 least-privilege roles, locks down `PUBLIC`, sets column-level `UPDATE` grants, creates `governance.execution_receipts` / `receipt_secrets`, and installs `record_execution_receipt` & `check_execution_receipt`. |
| `scripts/setup_db_security.py` | Safe Python runner substituting identifiers/literals via `psycopg2.sql` and configuring role passwords. |
| `scripts/add_pk_sequences.sql` | Optional idempotent PK sequence migration. |
| `test/test_sql_guard_mutations.py`, `test/test_impact_analyzer.py`, `test/test_approval_service.py`, `test/test_transaction_executor.py`, `test/test_crash_recovery.py`, `test/test_database_operations.py`, `test/test_database_permissions.py`, `test/test_fastapi_backend.py` | Unit and integration test suites covering AST mutation policy, impact previews, HMAC transition chains, rollbacks/snapshot drift, advisory-lock crash reconciliation, LangGraph interrupt/resume, live PG role ACLs, and FastAPI endpoints. |

---

## 6. How to Modify & Extend the Codebase in the Future

- **Adding a new PostgreSQL table**:
  1. Add it to `ALLOWED_TABLES` and `PRIMARY_KEY_COLUMNS` in `utils/sql_guard.py` (and fallback PKs in `PreviewCompiler._table_pk_cols` in `utils/preview_compiler.py`).
  2. Update `scripts/setup_postgres_roles.sql` (grants for `sql_agent_reader`, `sql_agent_writer` including column-level `UPDATE`, `sql_agent_deleter`, and the `p_target_table` check in `governance.record_execution_receipt`), then re-run `python scripts/setup_db_security.py`.
- **Allowing a new built-in SQL function in mutations**:
  1. Add its `sqlglot.exp` class to `ALLOWED_MUTATION_BUILTIN_FUNCS` and its lowercase name to `ALLOWED_PG_PROC_NAMES` in `utils/sql_guard.py`.
  2. Add the function name to the `pg_proc` query list in `DatabaseUtil.get_mutation_metadata` (`utils/database.py`). (Never allow volatile or `SECURITY DEFINER` functions.)
- **Adjusting row limits, TTLs, or four-eyes policy**:
  - Set `MAX_AFFECTED_ROWS` (hard-capped at `500` in both `utils/sql_guard.py` and `utils/impact_analyzer.py`), `APPROVAL_TTL_SECONDS`, `EXECUTION_LEASE_SECONDS`, `EXECUTION_MAX_GRACE_SECONDS`, and `ENFORCE_FOUR_EYES=true` (plus `APPROVAL_HMAC_SECRET` & `RECEIPT_HMAC_SECRET`) in `.env`.
- **Adding a new sub-agent route to the Supervisor**:
  1. Add the route literal to `RouterSchema.answer` in `models/schema.py`.
  2. Add the node, prompt instruction, and conditional edge mapping in `agents/data_agent.py`.
- **Adding a new FastAPI endpoint**:
  1. Define Pydantic schemas in `backend/schemas/`.
  2. Put business logic in `backend/services/`.
  3. Add the route in `backend/api/v1/` protected with `Depends(require_roles(...))` and register the router in `backend/api/v1/router.py` if it is a new module.
- **Verifying changes**:
  - Run `pytest test/` (and `pytest test/test_fastapi_backend.py`) after any edits to `agents/`, `utils/`, `models/`, or `backend/`.
