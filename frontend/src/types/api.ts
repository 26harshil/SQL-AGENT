export type OperationType = "SELECT" | "INSERT" | "UPDATE" | "DELETE";

export interface HealthComponentStatus {
  name: string;
  status: "healthy" | "degraded" | "unavailable";
  detail: string;
}

export interface HealthResponse {
  status: "healthy" | "degraded";
  version: string;
  auth_mode: string;
  enforce_four_eyes: boolean;
  components: HealthComponentStatus[];
  checked_at: string;
}

export interface AuthUserResponse {
  actor_id: string;
  roles: string[];
  auth_mode: string;
  csrf_token?: string;
}

export interface ExecutionHistoryItem {
  execution_id: string;
  category: string;
  operation_type: string;
  actor_id: string;
  user_request: string;
  target_name: string;
  status: string;
  duration_ms: number;
  affected_rows: number;
  approval_id?: string | null;
  summary: string;
  metadata: Record<string, unknown>;
  created_at: string;
}

export interface DashboardSummaryResponse {
  total_sql_executions: number;
  successful_queries: number;
  pending_approvals_count: number;
  etl_jobs_completed: number;
  activity_series: { date: string; sql: number; etl: number }[];
  recent_executions: ExecutionHistoryItem[];
  pending_approvals: {
    approval_id: string;
    operation_id: string;
    operation_type: string;
    target_table: string;
    risk_level: string;
    requested_by: string;
    expires_at: string;
    created_at: string;
  }[];
}

export interface ForeignKeyRef {
  constraint_name: string;
  source_table: string;
  source_columns: string[];
  target_table: string;
  target_columns: string[];
  delete_rule: string;
  update_rule: string;
}

export interface ColumnSchema {
  name: string;
  data_type: string;
  udt_name: string;
  is_nullable: boolean;
  has_default: boolean;
  column_default?: string | null;
  is_generated: boolean;
  is_primary_key: boolean;
  is_unique: boolean;
  ordinal_position: number;
  foreign_key?: ForeignKeyRef | null;
}

export interface TableSummary {
  name: string;
  schema_name: string;
  column_count: number;
  primary_keys: string[];
  foreign_key_count: number;
  has_enabled_triggers: boolean;
}

export interface SchemaListResponse {
  schemas: string[];
}

export interface TableSummaryListResponse {
  schema_name: string;
  tables: TableSummary[];
}

export interface TableDetailResponse {
  name: string;
  schema_name: string;
  columns: ColumnSchema[];
  primary_keys: string[];
  unique_constraints: { constraint_name: string; columns: string[] }[];
  foreign_keys: ForeignKeyRef[];
  referenced_by: ForeignKeyRef[];
  enabled_triggers: { trigger_name: string; enabled_mode: string }[];
  sample_rows: Record<string, unknown>[];
}

export interface ForeignKeyLookupOption {
  value: string | number;
  label: string;
}

export interface ChartHint {
  recommended: boolean;
  chart_type: "bar" | "line" | "pie" | "none";
  x_key?: string | null;
  y_keys: string[];
}

export interface SQLQueryResponse {
  execution_id: string;
  question: string;
  curated_question: string;
  generated_sql: string;
  normalized_sql?: string | null;
  sql_guard_passed: boolean;
  sql_guard_reason: string;
  llm_is_safe: "Yes" | "No";
  llm_comments: string;
  execution_status: "SUCCESS" | "REJECTED" | "FAILED";
  columns: string[];
  rows: Record<string, unknown>[];
  row_count: number;
  total_rows: number;
  truncated: boolean;
  execution_time_ms: number;
  explanation: string;
  chart_hint: ChartHint;
  error?: string | null;
}

export interface EditableField {
  name: string;
  data_type: string;
  udt_name: string;
  is_nullable: boolean;
  has_default: boolean;
  column_default?: string | null;
  is_primary_key: boolean;
  is_unique: boolean;
  current_value: unknown;
  proposed_value: unknown;
  foreign_key_table?: string | null;
  fk_options: ForeignKeyLookupOption[];
}

export interface OperationDraftResponse {
  draft_id: string;
  operation_type: "INSERT" | "UPDATE" | "DELETE";
  target_table: string;
  human_explanation: string;
  needs_clarification: boolean;
  clarification_question: string;
  missing_required_columns: string[];
  existing_records: Record<string, unknown>[];
  primary_key_columns: string[];
  editable_fields: EditableField[];
  all_columns: ColumnSchema[];
  fk_options_by_column: Record<string, ForeignKeyLookupOption[]>;
}

export interface BeforeAfterDiffRow {
  primary_key: unknown;
  changes: Record<string, { before: unknown; after: unknown }>;
}

export interface OperationPreviewResponse {
  operation_id: string;
  thread_id: string;
  approval_id?: string | null;
  plan_hash?: string | null;
  operation_type: "INSERT" | "UPDATE" | "DELETE";
  target_table: string;
  status: "PENDING_APPROVAL" | "BLOCKED" | "ERROR";
  normalized_sql: string;
  redacted_parameters: Record<string, unknown>;
  human_explanation: string;
  risk_level: string;
  affected_row_count: number;
  approved_max_rows: number;
  expires_at?: string | null;
  impact_summary: string;
  before_after_diff: BeforeAfterDiffRow[];
  preview_records: Record<string, unknown>[];
  proposed_insert_records: Record<string, unknown>[];
  foreign_key_warnings: string[];
  blocked_reasons: string[];
  sql_guard_passed: boolean;
  sql_guard_reason: string;
}

export interface OperationExecutionResponse {
  success: boolean;
  status: string;
  operation_id: string;
  approval_id?: string | null;
  operation_type: string;
  target_table: string;
  affected_rows: number;
  returned_records: Record<string, unknown>[];
  message: string;
  audit_reference?: string | null;
}

export interface DatasetInfo {
  dataset_id: string;
  name: string;
  format: string;
  row_count: number;
  columns: string[];
  source_type: string;
  created_at: string;
}

export interface DatasetPreviewResponse {
  dataset_id: string;
  name: string;
  format: string;
  columns: string[];
  column_types: Record<string, string>;
  total_rows: number;
  rows: Record<string, unknown>[];
}

export interface ETLJobCreatedResponse {
  job_id: string;
  job_type: "EXTRACT" | "TRANSFORM";
  status: string;
}

export interface ETLJobStatusResponse {
  job_id: string;
  job_type: string;
  status: string;
  current_step: string;
  generated_code: string;
  python_guard_passed?: boolean | null;
  python_guard_reason: string;
  sandbox_status: string;
  sandbox_stdout: string;
  before_row_count?: number | null;
  after_row_count?: number | null;
  output_dataset_id?: string | null;
  error?: string | null;
  created_at: string;
  completed_at?: string | null;
}
