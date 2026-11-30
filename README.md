# ⚡ SQL-AGENT: Autonomous Data Analysis & Sandboxed ETL Multi-Agent Framework

[![Python Version](https://img.shields.io/badge/python-3.11%2B-blue.svg)](https://www.python.org/)
[![LangGraph](https://img.shields.io/badge/orchestration-LangGraph-orange.svg)](https://github.com/langchain-ai/langgraph)
[![LangChain](https://img.shields.io/badge/framework-LangChain-green.svg)](https://github.com/langchain-ai/langchain)
[![Database](https://img.shields.io/badge/database-PostgreSQL-336791.svg)](https://www.postgresql.org/)
[![Docker](https://img.shields.io/badge/sandbox-Docker%20Isolated-2496ED.svg)](https://www.docker.com/)
[![AST Guard](https://img.shields.io/badge/security-AST%20sqlglot%20%26%20PythonGuard-blueviolet.svg)](https://github.com/tobymao/sqlglot)
[![UI](https://img.shields.io/badge/interface-Next.js%20%2B%20FastAPI-000000.svg)](https://nextjs.org/)

A production-grade, defense-in-depth multi-agent system built with **LangGraph**, **LangChain**, **PostgreSQL**, and **Docker**. The platform provides an autonomous conversational interface that intelligently routes requests between **Natural Language to Read-Only SQL Analytics** and **Automated, Sandboxed ETL Pipeline Operations**.

Every query and script is protected by deterministic Abstract Syntax Tree (AST) guardrails, dual-stage LLM safety judges, read-only database transaction limits, and network-isolated Docker sandbox runtimes.

---

## 📑 Table of Contents

- [Key Features](#-key-features)
- [System Architecture](#-system-architecture)
  - [1. Master Data Agent (Supervisor / Router)](#1-master-data-agent-supervisor--router)
  - [2. SQL Analyst Agent (NL-to-SQL + Dual-Stage Guardrails)](#2-sql-analyst-agent-nl-to-sql--dual-stage-guardrails)
  - [3. ETL Analyst Agent (ReAct Loop + Isolated Docker Sandbox)](#3-etl-analyst-agent-react-loop--isolated-docker-sandbox)
  - [4. Defense-in-Depth Security Matrix](#4-defense-in-depth-security-matrix)
- [Project Directory Structure](#-project-directory-structure)
- [State Schemas & Data Contracts](#-state-schemas--data-contracts)
- [Detailed Component Breakdown](#-detailed-component-breakdown)
  - [LLM Selection & Provider Fallbacks (`utils/llm_picks.py`)](#llm-selection--provider-fallbacks-utilsllm_pickspy)
  - [Deterministic SQL AST Guard (`utils/sql_guard.py`)](#deterministic-sql-ast-guard-utilssql_guardpy)
  - [Deterministic Python AST Guard (`utils/python_guard.py`)](#deterministic-python-ast-guard-utilspython_guardpy)
  - [Database Connector & Schema Introspection (`utils/database.py`)](#database-connector--schema-introspection-utilsdatabasepy)
  - [ETL Toolkit & Docker Sandbox Runner (`utils/etl_tools.py` & `utils/sandbox_runner.py`)](#etl-toolkit--docker-sandbox-runner-utilsetl_toolspy--utilssandbox_runnerpy)
  - [Full-Stack Web Studio (`backend/` & `frontend/`)](#full-stack-web-studio-backend--frontend)
- [Database Schema (Ride-Sharing Domain)](#-database-schema-ride-sharing-domain)
- [Installation & Setup](#-installation--setup)
  - [1. Prerequisites](#1-prerequisites)
  - [2. Clone & Install Dependencies](#2-clone--install-dependencies)
  - [3. Configure Environment Variables](#3-configure-environment-variables)
  - [4. Seed PostgreSQL Database](#4-seed-postgresql-database)
  - [5. Build Docker ETL Sandbox Image](#5-build-docker-etl-sandbox-image)
- [Usage & Execution](#-usage--execution)
  - [1. Launch Full-Stack Web Studio (FastAPI + Next.js)](#1-launch-full-stack-web-studio-fastapi--nextjs)
  - [2. CLI Execution via Data Agent](#2-cli-execution-via-data-agent)
  - [3. Execute Sub-Agents Directly](#3-execute-sub-agents-directly)
  - [4. Generate Graph Architecture Diagrams](#4-generate-graph-architecture-diagrams)
  - [5. Run Unit & Security Test Suites](#5-run-unit--security-test-suites)
- [Security & Hardening Specifications](#-security--hardening-specifications)
- [Developer & AI Agent Reference Guide](#-developer--ai-agent-reference-guide)

---

## 🌟 Key Features

- **Autonomous Intent Routing**: Distinguishes natural-language database analytical questions from external API ingestion and file transformation pipelines using structured classification.
- **Natural Language to Read-Only SQL**:
  - Dynamically introspects live PostgreSQL table schemas, column types, and sample records.
  - Automatically curates ambiguous prompts into precise queries.
  - Generates dialect-accurate PostgreSQL queries with default result limiting (`LIMIT 10`).
- **Deterministic SQL AST Guard (`sqlglot`)**:
  - Validates query structure at the parser level before database dispatch.
  - Strictly restricts statements to `SELECT` and blocks multi-statement SQL injection attacks.
  - Walks the AST to detect and reject dangerous DDL (`DROP`, `ALTER`, `CREATE`, `TRUNCATE`) or DML mutations (`INSERT`, `UPDATE`, `DELETE`).
- **Structured LLM Security Judge**:
  - Acts as a secondary semantic reviewer enforcing read-only constraints using Pydantic structured output.
- **Transaction-Level Database Isolation**:
  - Sets `SET TRANSACTION READ ONLY;` with execution and idle timeouts (`10s` / `15s`) to prevent long-running queries or lock contention.
- **Automated REST API Ingestion**:
  - Ingests structured JSON data from external REST APIs directly into tabular formats (`CSV`, `JSON`, `Parquet`).
- **Pre-Execution Python AST Validation (`PythonGuard`)**:
  - Analyzes LLM-generated Pandas transformation scripts using Python's `ast` visitor.
  - Forbids system-level, process-spawning, or network imports (`os`, `sys`, `subprocess`, `socket`, `requests`, `urllib`, `shutil`, `ctypes`, `pickle`).
  - Disallows hazardous built-in functions (`exec`, `eval`, `compile`, `__import__`, `globals`, `locals`).
- **Hardened Docker Sandbox Execution (`SandboxRunner`)**:
  - Runs Pandas transformations in an air-gapped container (`--network none`) with zero network egress.
  - Enforces read-only root filesystems, ephemeral `/tmp` memory mounts (`tmpfs`), non-root execution (`worker` user), and hard CPU/RAM limits (`1.0 CPU`, `512MB RAM`).
  - Guards against path traversal using absolute directory containment checks.
- **Full-Stack Web Studio (`backend/` & `frontend/`)**:
  - FastAPI REST + SSE backend (`backend/main.py`) with JWT/CSRF auth, two-phase HITL mutation staging/approval, schema exploration, and background ETL job orchestration.
  - Next.js + React web interface (`frontend/`) for natural-language SQL analytics, controlled INSERT/UPDATE/DELETE mutation previews & approvals, ER diagram exploration, ETL pipelines, and audit logs.

---

## 🏗 System Architecture

### 1. Master Data Agent (Supervisor / Router)

The entry point for all queries. It uses a structured LLM classifier to inspect user requests and route them to either the SQL Analyst or the ETL Analyst.

```mermaid
flowchart TD
    START([START]) --> RouterNode[router_node: Classify Intent with LLM]
    RouterNode --> RouteDecision{route_response}
    RouteDecision -->|sql| SQLNode[sql_node: Invoke SQL Analyst Graph]
    RouteDecision -->|database_write| DBOpsNode[db_ops_node: Invoke Database Operations Agent]
    RouteDecision -->|etl| ETLNode[etl_node: Invoke ETL Analyst Graph]
    RouteDecision -->|clarify| ClarifyNode[clarify_node: Ask User Clarification]
    SQLNode --> END([END: Return Results])
    DBOpsNode --> END([END: Return Approval Prompt or Outcome])
    ETLNode --> END([END: Return Results])
    ClarifyNode --> END([END: Return Clarification])
```

### 4. Database Operations Agent (Controlled DML + HITL Approval)

```mermaid
flowchart TD
    START([START]) --> Introspect[introspect_schema: Live PK/FK/Trigger Metadata]
    Introspect --> Plan[plan_operation: Structured LLM or Clarification]
    Plan -->|needs_clarification| END([END: Ask Missing Fields])
    Plan --> Guard[validate_sql: SQLGuard AST + Predicate & Function Policy]
    Guard -->|rejected| END([END: Blocked & Audited])
    Guard -->|valid| Impact[analyze_impact: AST PreviewCompiler + Trigger/Cascade Gate]
    Impact -->|blocked / > MAX_AFFECTED_ROWS| END([END: Blocked & Audited])
    Impact --> HITL[human_approval: Persist PENDING + Plan Hash + interrupt]
    HITL -->|Command resume| Exec[verify_and_execute: Claim + SERIALIZABLE + Advisory Fence + Receipt]
    Exec --> END([END: Commit / Rollback / UNKNOWN + Audit])
```

---

### 2. SQL Analyst Agent (NL-to-SQL + Dual-Stage Guardrails)

A sequential pipeline with two-tier security validation: deterministic AST parsing followed by an LLM safety judge.

```mermaid
flowchart TD
    START([START]) --> CurateQues[curate_ques: Refine & clarify user question]
    CurateQues --> QueryContext[prompt_query_context: Introspect live PostgreSQL schema & samples]
    QueryContext --> GenerateSQL[generate_sql: Generate PostgreSQL query with LIMIT 10]
    GenerateSQL --> DeterministicGuard[deterministic_sql_guard: AST validation via sqlglot]
    
    DeterministicGuard --> CheckAST{AST Passed?}
    CheckAST -->|No| CanceledSQL[canceled_sql: Log rejection reason & abort]
    CheckAST -->|Yes| LLMJudge[is_safe_sql: LLM Judge validates query semantics]
    
    LLMJudge --> CheckJudge{Judge Approved?}
    CheckJudge -->|No| CanceledSQL
    CheckJudge -->|Yes| ExecuteSQL[execute_sql: Run read-only query in PostgreSQL]
    
    ExecuteSQL --> FormatAnswer[represent_final_answer: Synthesize result into plain language]
    FormatAnswer --> END([END])
    CanceledSQL --> END([END])
```

---

### 3. ETL Analyst Agent (ReAct Loop + Isolated Docker Sandbox)

A cyclic tool-calling ReAct agent capable of extracting API payloads and running secured Pandas transformations inside Docker.

```mermaid
flowchart TD
    START([START]) --> LLMNode[llm_node: Plan pipeline & invoke tools]
    LLMNode --> CheckTool{Tool calls present?}
    CheckTool -->|Yes| ToolNode[tool_node: Dispatch tool call]
    
    subgraph ToolsAvailable["Registered Tools"]
        ExtractTool["extract_load_tool: Fetch API to CSV / JSON / Parquet"]
        TransformTool["transform_load_tool: Inspect schema, generate Pandas & execute"]
    end
    
    ToolNode --> ToolsAvailable
    ToolsAvailable --> PythonAST["PythonGuard AST Check"]
    PythonAST --> DockerRun["Docker Sandbox: --network none, 512MB RAM"]
    DockerRun --> ToolNode
    ToolNode --> LLMNode
    CheckTool -->|No| END([END: Final ETL Status])
```

---

### 4. Defense-in-Depth Security Matrix

| Layer | Component | Mechanism | Threat Addressed |
| :--- | :--- | :--- | :--- |
| **SQL Syntax & AST** | `SQLGuard` (`sqlglot`) | Parses SQL AST; allows only single `exp.Select`; walks AST to reject forbidden nodes (`Insert`, `Update`, `Delete`, `Drop`, `Alter`, `Create`, `TruncateTable`). | SQL Injection, DDL schema tampering, accidental data mutation, multi-statement chaining. |
| **SQL Semantic Review** | `is_safe_sql` (`JudgeSchema`) | LLM Judge verifies intent; confirms read-only semantics. | Prompt injection, subtle evasion attempts, administrative stored procedures. |
| **Database Engine** | `DatabaseUtil` (`psycopg2`) | Sets `SET TRANSACTION READ ONLY;`, `statement_timeout = '10s'`, `idle_in_transaction_session_timeout = '15s'`. | Write operations at the engine level, denial-of-service from runaway queries. |
| **Python Code AST** | `PythonGuard` (`ast`) | Pre-execution AST visitor checks code; bans modules (`os`, `sys`, `subprocess`, `socket`, `requests`, `urllib`, `shutil`, `ctypes`) and calls (`exec`, `eval`, `compile`). | Arbitrary code execution, host file read/write, reverse shells, supply-chain attacks. |
| **Execution Sandbox** | `SandboxRunner` (`Docker`) | Non-root `worker` (uid 10001), `--network none`, `--read-only` root, `--tmpfs /tmp`, strict CPU/memory limits, path containment validation. | Container breakout, network exfiltration, resource exhaustion, host filesystem tampering. |

---

## 📁 Project Directory Structure

```
SQL-AGENT/
│
├── .env.example                      # Template for environment variables (NO API keys included)
├── .gitignore                        # Git exclusion rules
├── .python-version                   # Python runtime pin (3.11+)
├── pyproject.toml                    # UV / Pip project metadata and dependencies
├── uv.lock                           # Locked dependency graph
├── README.md                         # Project documentation and architectural specification
├── main.py                           # CLI entry point for sample agent invocations
├── feed_db.py                        # Database setup: DDL schema definition & CSV data loader
├── test_schema_details.txt           # Sample dump of introspected schema metadata and sample rows
│
├── agents/                           # LangGraph agent definitions & graph exporters
│   ├── data_agent.py                 # Supervisor router agent (sql, database_write, etl, clarify)
│   ├── database_operations.py        # Checkpointed HITL Database Operations Agent
│   ├── data_agent_graph.png          # Exported Mermaid visualization of Master Data Agent
│   ├── data_graph.py                 # Graph visualization exporter for Data Agent
│   ├── etl_analyst.py                # ReAct ETL agent with extraction & transformation tools
│   ├── etl_analyst_graph.png         # Exported Mermaid visualization of ETL Analyst
│   ├── etl_graph.py                  # Graph visualization exporter for ETL Analyst
│   ├── sql_analyst.py                # Multi-node SQL generation, AST guard & execution agent
│   ├── sql_agent_graph.png           # Exported Mermaid visualization of SQL Analyst
│   └── sql_agent_graph.py            # Graph visualization exporter for SQL Analyst
│
├── models/                           # Pydantic schemas and state specifications
│   ├── schema.py                     # AgentSchema, JudgeSchema, ETLAgentSchema, RouterSchema, DataAgentSchema
│   ├── operation_schema.py           # DatabaseOperationPlan, ImpactAnalysisResult, OperationExecutionResult
│   └── approval_schema.py            # ApprovalRecord, ApprovalStateEvent, AuditEvent
│
├── utils/                            # Security guards, database connectors, and toolkits
│   ├── approval_service.py           # Canonical plan hashing, HMAC transition chain & fenced reconciler
│   ├── audit_logger.py               # Durable redacted mutation audit log
│   ├── canonical.py                  # Typed canonical JSON serializer & advisory lock key derivation
│   ├── database.py                   # Role-separated PostgreSQL connections & mutation metadata introspection
│   ├── database_writer.py            # Thin compatibility re-exports for role connections
│   ├── etl_tools.py                  # API fetching, schema inspection, and sandbox integration
│   ├── impact_analyzer.py            # Deterministic AST-compiled impact analyzer & trigger/FK gate
│   ├── llm_picks.py                  # Multi-provider LLM factory (Gemini, OpenRouter, Groq)
│   ├── preview_compiler.py           # Deterministic SQLGlot AST-to-SELECT preview compiler
│   ├── python_guard.py               # Deterministic Python AST validator for generated Pandas code
│   ├── sandbox_runner.py             # Docker container manager with hardened runtime isolation
│   ├── sql_guard.py                  # Deterministic SQL AST validator (SELECT + controlled DML)
│   └── transaction_executor.py       # SERIALIZABLE fenced executor with pre/post-DML row limits & receipts
│
├── scripts/                          # PostgreSQL security & migration scripts
│   ├── setup_postgres_roles.sql      # Least-privilege 4-role setup, governance schema & ACL audit
│   ├── setup_db_security.py          # Identifier-safe Python runner for role & secret setup
│   └── add_pk_sequences.sql          # Optional idempotent PK sequence migration
│
├── sandbox/                          # Docker container assets for isolated transformation execution
│   ├── Dockerfile                    # Slim Python 3.11 container with non-root user
│   ├── requirements.txt              # Sandbox dependencies (pandas, pyarrow)
│   └── worker.py                     # Secure entry point with path containment validation
│
├── backend/                          # FastAPI REST API server for the web studio
│   ├── main.py                       # FastAPI application entry point & CORS/lifespan setup
│   ├── config.py                     # Backend configuration & environment settings
│   ├── api/v1/                       # Versioned API endpoints (auth, dashboard, etl, health, history_audit, operations, schema, sql)
│   ├── dependencies/                 # FastAPI auth & request dependencies
│   ├── schemas/                      # API request/response Pydantic schemas
│   └── services/                     # Business logic services (etl_job, history, operation_draft, schema, sql)
│
├── frontend/                         # Next.js (React/TypeScript) web interface
│   ├── package.json                  # Frontend dependencies & scripts
│   ├── src/app/                      # Next.js App Router pages (audit, etl, history, schema, settings, sql)
│   ├── src/components/               # UI components (layout, providers, schema ER diagram, shared, sql, ui)
│   ├── src/lib/                      # API client & utility helpers
│   ├── src/stores/                   # Zustand workspace state store
│   ├── src/types/                    # TypeScript API type definitions
│   └── tests/                        # Frontend component tests
│
├── test/                             # Automated security, concurrency, recovery & unit test suites
│   ├── test_approval_service.py      # Canonical hashing, HMAC transition chain, four-eyes & replay tests
│   ├── test_crash_recovery.py        # Advisory-lock race, reconciler lock-hold & UNKNOWN recovery tests
│   ├── test_database_operations.py   # Supervisor routing, clarification, SqliteSaver interrupt/resume & regressions
│   ├── test_database_permissions.py  # Live PostgreSQL 4-role ACL, column & receipt boundary tests
│   ├── test_fastapi_backend.py       # FastAPI backend endpoint & integration tests
│   ├── test_impact_analyzer.py       # UPDATE FROM duplicate match, trigger/FK gates & INSERT SELECT projection tests
│   ├── test_python_guard.py          # Unit tests verifying PythonGuard AST rules
│   ├── test_sql_guard.py             # Legacy read-only SQLGuard AST tests
│   ├── test_sql_guard_mutations.py   # Mutation AST, predicate, volatility & ON CONFLICT tests
│   └── test_transaction_executor.py  # Rollback, row limits, snapshot drift & live PostgreSQL DELETE tests
│
├── data/                             # Seed dataset and file pipeline storage
│   ├── payments.csv                  # Ride-sharing payment transactions
│   ├── ratings.csv                   # User and driver ride ratings
│   ├── rides.csv                     # Historical ride records
│   ├── users.csv                     # User accounts (riders and drivers)
│   ├── vehicles.csv                  # Driver vehicle registration details
│   ├── extract/                      # Destination directory for extracted raw API outputs
│   └── transform/                    # Destination directory for transformed analytical datasets
│
└── raw_data/                         # Temporary working directory for sandbox job isolation
    └── extracted_data.csv            # Sample extracted API dataset
```

---

## 📊 State Schemas & Data Contracts

All agents communicate using structured Pydantic models defined in [`models/schema.py`](models/schema.py).

### 1. `AgentSchema` (SQL Analyst State)
State representation for [`agents/sql_analyst.py`](agents/sql_analyst.py):

| Field | Type | Default | Description |
| :--- | :--- | :--- | :--- |
| `messages` | `Annotated[List[Any], add]` | `[]` | Append-only message history for the conversational run. |
| `user_question` | `str` | `""` | The original raw question provided by the user. |
| `curated_ques` | `str` | `""` | Normalized and rephrased query optimized for SQL translation. |
| `prompt_query_context` | `str` | `""` | Schema details and system instructions injected into the LLM prompt. |
| `generated_sql_query` | `str` | `""` | Raw or normalized PostgreSQL statement generated by the model. |
| `sql_guard_passed` | `bool` | `False` | Boolean flag indicating whether the deterministic AST guard approved the query. |
| `sql_guard_reason` | `str` | `""` | Explanatory message from the deterministic AST guard. |
| `normalized_sql` | `Optional[str]` | `None` | Formatted, dialect-standardized SQL string produced by `sqlglot`. |
| `is_safe` | `Literal["Yes", "No"]` | `"No"` | Verdict from the LLM security reviewer. |
| `comments` | `str` | `""` | Feedback and justification from the LLM security reviewer. |
| `sql_query_execution_result`| `str` | `""` | Stringified tabular output from PostgreSQL execution. |
| `final_answer` | `str` | `""` | Synthesized natural-language response presented to the user. |

### 2. `JudgeSchema` (Structured Output)
Enforces strict JSON formatting from the LLM safety judge:
```python
class JudgeSchema(BaseModel):
    answer: Literal["Yes", "No"] = Field(..., description="Indicates whether the generated SQL query is safe to execute or not")
    comments: str = Field(..., description="Additional comments or feedback from the judge regarding the SQL query")
```

### 3. `RouterSchema` (Structured Output)
Used by the supervisor in [`agents/data_agent.py`](agents/data_agent.py) for intent classification:
```python
class RouterSchema(BaseModel):
    answer: Literal["sql", "etl"] = Field(..., description="Indicates whether the user's question is related to SQL or ETL operations")
    comments: str = Field(..., description="Additional comments or feedback regarding the classification of the user's question")
```

### 4. `ETLAgentSchema` (ETL Analyst State)
```python
class ETLAgentSchema(BaseModel):
    messages: Annotated[List[Any], add] = Field(default_factory=list, description="List of messages to be processed by the ETL agent")
```

### 5. `DataAgentSchema` (Supervisor State)
```python
class DataAgentSchema(BaseModel):
    messages: Annotated[List[Any], add] = Field(default_factory=list, description="List of messages to be processed by the Data agent")
    route_response: str = Field(default="", description="The response from the router indicating whether to route to SQL or ETL operations")
```

---

## 🔧 Detailed Component Breakdown

### LLM Selection & Provider Fallbacks (`utils/llm_picks.py`)
Centralized model factory supporting primary and fallback providers:
- **Primary Provider**: **Google Gemini** via `langchain-google-genai` (configured with `GOOGLE_API_KEY`, defaulting to `gemini-3.7-flash` or custom `GEMINI_MODEL`).
- **Dynamic Fallbacks**: If `GOOGLE_API_KEY` is not detected in `.env`, the factory automatically switches to:
  1. **OpenRouter** (`OPENROUTER_API_KEY` with `ChatOpenAI`, configurable base URL and model).
  2. **Groq** (`GROQ_API_KEY` with `ChatGroq`, default `llama-3.3-70b-versatile`).
- **Complexity Tiers**:
  - `low`: Low latency, temperature 0. Used for query curation, intent classification, and answer synthesis.
  - `medium`: Analytical reasoning, temperature 0. Used for SQL generation, safety judging, and ReAct tool selection.
  - `high`: Reserved for deep reasoning and complex transformations.

### Deterministic SQL AST Guard (`utils/sql_guard.py`)
Built on `sqlglot`, providing deterministic, parser-level query validation:
- Parses the query specifically using the PostgreSQL dialect.
- Validates that the input contains **exactly one** SQL statement, defeating semicolon-based injection.
- Ensures the top-level AST statement is strictly an instance of `exp.Select`.
- Traverses every node in the AST (`statement.walk()`) to ensure no forbidden operations exist anywhere within subqueries or CTEs:
  - `exp.Insert`, `exp.Update`, `exp.Delete`, `exp.Drop`, `exp.Alter`, `exp.Create`, `exp.TruncateTable`.
- Transpiles and normalizes the approved query back into standard PostgreSQL SQL (`statement.sql(dialect="postgres")`).

### Deterministic Python AST Guard (`utils/python_guard.py`)
Inspects LLM-generated transformation code prior to sandbox submission using Python's native `ast` library:
- **Forbidden Imports**: Blocks imports of operating system or networking modules (`os`, `sys`, `subprocess`, `socket`, `shutil`, `ctypes`, `requests`, `urllib`, `http`, `pickle`, `multiprocessing`, `threading`, etc.).
- **Forbidden Function Calls**: Intercepts dynamic evaluation or inspection calls (`exec()`, `eval()`, `compile()`, `__import__()`, `globals()`, `locals()`, `breakpoint()`).
- Returns a structured `PythonValidationResult(is_safe, reason)`.

### Database Connector & Schema Introspection (`utils/database.py`)
Encapsulates PostgreSQL interaction via `psycopg2`:
- **`schema_details(schema_name="public")`**: Dynamically queries `information_schema.tables` and `information_schema.columns` to extract table names, column names, and data types. Gathers up to 5 live sample records per table (`LIMIT 5`) to supply realistic few-shot context to the SQL generator.
- **`execute_sql(query)`**: Executes queries with read-only transaction guarantees:
  ```sql
  SET TRANSACTION READ ONLY;
  SET LOCAL statement_timeout = '10s';
  SET LOCAL idle_in_transaction_session_timeout = '15s';
  ```
  Safely truncates maximum fetched records to 1,000 rows to prevent host memory exhaustion.

### ETL Toolkit & Docker Sandbox Runner (`utils/etl_tools.py` & `utils/sandbox_runner.py`)
- **API Extraction (`ETLTools.extract_load`)**: Fetches remote REST API JSON responses using standard library HTTP clients, normalizes nested objects via `pd.json_normalize`, and exports to CSV, JSON, or Parquet.
- **Context Generation (`ETLTools.transform_load_context`)**: Reads sample rows and column types from input files to inform the code-generation prompt.
- **Sandbox Orchestration (`SandboxRunner` & `ETLSandboxService`)**:
  - Creates a dedicated, ephemeral job folder for each run (`raw_data/jobs/job_<uuid>`).
  - Stages the input dataset and writes `job.py`.
  - Executes the script within `sql-agent-etl-sandbox` with the following parameters:
    ```bash
    docker run --rm \
      --network none \
      --cpus=1.0 \
      --memory=512m \
      --pids-limit=64 \
      --read-only \
      --tmpfs /tmp:rw,noexec,nosuid,size=64m \
      --mount type=bind,source=<job_dir>/input,target=/workspace/input,readonly \
      --mount type=bind,source=<job_dir>/output,target=/workspace/output \
      --mount type=bind,source=<job_dir>/job.py,target=/workspace/job.py,readonly \
      sql-agent-etl-sandbox /workspace/job.py
    ```
  - Verifies that output files exist, are non-empty, and contain readable data (`_validate_output_file`) before publishing to the target destination.

### Full-Stack Web Studio (`backend/` & `frontend/`)
Provides a Next.js + FastAPI interface for executing SQL analytics, controlled HITL database mutations (`INSERT`, `UPDATE`, `DELETE`), and sandboxed ETL jobs:
- **System Health Probes (`/api/v1/health`)**: Live checks for PostgreSQL connectivity, `data/governance.db`, and Docker daemon availability.
- **SQL & Mutation Workspaces (`/sql`)**:
  - Read-only natural-language SQL analytics with live SSE streaming, AST validation badges, and chart hints.
  - Two-phase controlled DML (`INSERT`, `UPDATE`, `DELETE`) workspace with dynamic schema-driven forms, `PreviewCompiler` impact analysis (before/after row diffs & risk level), and cryptographic HITL approval/cancellation.
- **Schema Explorer & Audit (`/schema`, `/history`, `/audit`)**:
  - Interactive ER diagram and live table metadata explorer.
  - Execution history and redacted mutation audit log feed.
- **ETL Pipeline Studio (`/etl`)**:
  - Async REST API extraction with SSRF protection and Docker-sandboxed Pandas transformation with dataset preview and download.

---

## 🗄 Database Schema (Ride-Sharing Domain)

The system includes a preconfigured relational schema populated by [`feed_db.py`](feed_db.py) from CSV files in [`data/`](data/):

```mermaid
erDiagram
    USERS ||--o{ VEHICLES : "owns / drives"
    USERS ||--o{ RIDES : "requests as rider"
    USERS ||--o{ RIDES : "fulfills as driver"
    USERS ||--o{ PAYMENTS : "pays"
    USERS ||--o{ RATINGS : "rates as rider"
    USERS ||--o{ RATINGS : "rated as driver"
    RIDES ||--o{ PAYMENTS : "billed for"
    RIDES ||--o{ RATINGS : "evaluated in"

    USERS {
        int user_id PK
        string first_name
        string last_name
        string email UK
        string phone
        string city
        string province
        string user_type
        date signup_date
        boolean is_active
    }

    VEHICLES {
        int vehicle_id PK
        int driver_id FK
        string make
        string model
        int year
        string license_plate UK
        string color
        boolean is_active
    }

    RIDES {
        int ride_id PK
        int rider_id FK
        int driver_id FK
        timestamp requested_at
        timestamp pickup_time
        timestamp dropoff_time
        decimal pickup_latitude
        decimal pickup_longitude
        decimal dropoff_latitude
        decimal dropoff_longitude
        decimal distance_km
        decimal fare
        decimal surge_multiplier
        string status
        string cancellation_reason
    }

    PAYMENTS {
        int payment_id PK
        int ride_id FK
        int user_id FK
        decimal amount
        string payment_method
        string payment_status
        string transaction_id UK
        timestamp payment_time
    }

    RATINGS {
        int rating_id PK
        int ride_id FK
        int rider_id FK
        int driver_id FK
        int rating
        string comment
        timestamp rated_at
    }
```

---

## ⚙️ Installation & Setup

### 1. Prerequisites
- **Python 3.11+** installed.
- **PostgreSQL 14+** running and accessible.
- **Docker Desktop** or Docker Engine running (for isolated ETL transformations).
- Package manager: [`uv`](https://github.com/astral-sh/uv) (recommended) or standard `pip`.

### 2. Clone & Install Dependencies

```bash
git clone <repository-url>
cd SQL-AGENT

# Using uv (recommended)
uv sync

# Or using standard pip and venv
python -m venv .venv
# Windows:
.venv\Scripts\activate
# Linux/macOS:
source .venv/bin/activate

pip install -e .
```

### 3. Configure Environment Variables

Copy the provided [`.env.example`](.env.example) file to `.env`:

```bash
cp .env.example .env
```

Populate `.env` with your local database credentials and your chosen LLM provider API key:

```dotenv
# ==============================================================================
# Database Configuration (PostgreSQL)
# ==============================================================================
HOST=localhost
PORT=5432
USER=postgres
PASSWORD=your_postgres_password_here
DATABASE=postgres

# ==============================================================================
# Primary LLM Provider: Google Gemini
# ==============================================================================
GOOGLE_API_KEY=your_google_api_key_here
GEMINI_MODEL=gemini-3.7-flash

# ==============================================================================
# Optional Fallback Provider 1: OpenRouter (Used if GOOGLE_API_KEY is unset)
# ==============================================================================
# OPENROUTER_API_KEY=your_openrouter_api_key_here
# LLM_MODEL=nvidia/nemotron-3-ultra-550b-a55b:free
# LLM_BASE_URL=https://openrouter.ai/api/v1

# ==============================================================================
# Optional Fallback Provider 2: Groq (Used if GOOGLE_API_KEY & OPENROUTER are unset)
# ==============================================================================
# GROQ_API_KEY=your_groq_api_key_here
# GROQ_MODEL=llama-3.3-70b-versatile
```

> [!IMPORTANT]
> Never commit actual API keys or database passwords to version control. The repository ignores `.env` by default.

### 4. Seed PostgreSQL Database
Run the loader script to create schemas, relational constraints, foreign keys, indexes, and bulk-load sample data from `data/*.csv`:

```bash
# Using uv
uv run python feed_db.py

# Using standard python
python feed_db.py
```

### 5. Build Docker ETL Sandbox Image
Build the container image used by `SandboxRunner` to safely execute generated Pandas code:

```bash
docker build -t sql-agent-etl-sandbox ./sandbox
```

---

## 🚀 Usage & Execution

### 1. Launch Full-Stack Web Studio (FastAPI + Next.js)
Start the FastAPI backend server and Next.js frontend:

```bash
# Terminal 1: Start FastAPI backend
uv run uvicorn backend.main:app --reload --port 8000

# Terminal 2: Start Next.js frontend
cd frontend
npm install
npm run dev
```
Open your browser at `http://localhost:3000` (API docs at `http://localhost:8000/api/docs`).

---

### 2. CLI Execution via Data Agent
Run the main script or invoke the supervisor agent programmatically:

```bash
python main.py
```

Programmatic invocation example:
```python
from agents.data_agent import data_agent
from langchain_core.messages import HumanMessage

# 1. Analytical Database Query (Dispatches to SQL Analyst)
response_sql = data_agent.invoke({
    "messages": [HumanMessage(content="What are the top 5 most common payment methods and their total revenue?")],
    "route_response": ""
})
print("SQL Analyst Output:", response_sql["messages"][-1])

# 2. External API Ingestion & Transformation (Dispatches to ETL Analyst)
response_etl = data_agent.invoke({
    "messages": [HumanMessage(content="Extract data from 'https://pokeapi.co/api/v2/pokemon' and save it to data/extract as a csv")],
    "route_response": ""
})
print("ETL Analyst Output:", response_etl["messages"][-1])
```

---

### 3. Execute Sub-Agents Directly

Run the SQL Analyst Agent individually:
```bash
python agents/sql_analyst.py
```

Run the ETL Analyst Agent individually:
```bash
python agents/etl_analyst.py
```

---

### 4. Generate Graph Architecture Diagrams
Regenerate Mermaid-based architecture diagrams:

```bash
python agents/data_graph.py       # Outputs data_agent_graph.png
python agents/etl_graph.py        # Outputs agents/etl_analyst_graph.png
python agents/sql_agent_graph.py  # Outputs sql_agent_graph.png
```

---

### 5. Run Unit & Security Test Suites
Verify that SQL and Python guardrails are functioning as expected:

```bash
# Run SQL AST Guard tests (covers safe queries, DML, DDL, injections)
python test/test_sql_guard.py

# Run Python AST Guard tests (covers safe Pandas code, forbidden imports, forbidden calls)
python test/test_python_guard.py
```

---

## 🛡 Security & Hardening Specifications

1. **Deterministic SQL Guard (`SQLGuard`)**:
   - Every generated SQL string is parsed into an AST via `sqlglot` before database interaction.
   - If a query fails parsing, contains multiple statements, or contains anything other than a read-only `SELECT`, it is aborted.
2. **Semantic Judge (`is_safe_sql`)**:
   - Analyzes queries for subtle destructive logic, stored procedure calls, or prompt injections using structured Pydantic output.
3. **Engine-Level Isolation**:
   - Queries are executed inside transactions explicitly declared as `SET TRANSACTION READ ONLY;`.
   - Timeouts prevent resource exhaustion (`statement_timeout = '10s'`).
4. **Deterministic Python Guard (`PythonGuard`)**:
   - Parses generated code into Python AST nodes.
   - Prevents execution of scripts importing dangerous modules (`os`, `subprocess`, `socket`, `requests`, `urllib`, etc.) or invoking dangerous functions (`exec`, `eval`, `compile`).
5. **Air-Gapped Docker Sandbox (`SandboxRunner`)**:
   - Network isolation (`--network none`) prevents data exfiltration.
   - Read-only root filesystem prevents container compromise.
   - Non-root user execution (`uid 10001`) prevents privilege escalation.
   - Resource limits prevent CPU and memory exhaustion.
   - Path containment checks prevent directory traversal attacks.

---

## 🧠 Developer & AI Agent Reference Guide

> **Guidelines for developers and autonomous agents modifying or extending this codebase:**

1. **State Isolation**:
   - Keep agent states separated using the schemas in [`models/schema.py`](models/schema.py).
   - Use `AgentSchema` for SQL workflows, `ETLAgentSchema` for ETL workflows, and `DataAgentSchema` for the router.
2. **Message Accumulation**:
   - Message lists are declared as `Annotated[List[Any], add]`. Always append new messages rather than overwriting the entire history.
3. **Dynamic Schema Introspection**:
   - Do not hardcode database column names or schemas in agent prompts. Always rely on `DatabaseUtil.schema_details()` to ensure live schema synchronization.
4. **Guardrail Integrity**:
   - Never bypass `SQLGuard` or `PythonGuard` when adding new features.
   - Always run the unit test suites in [`test/`](test/) when modifying security utilities or agent nodes.
5. **Extending Routing**:
   - To introduce a new agent domain (such as a Reporting or Vector Search Agent), add the new category to `RouterSchema.answer`, implement the corresponding agent graph, and register the node in [`agents/data_agent.py`](agents/data_agent.py).
