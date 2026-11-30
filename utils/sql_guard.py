from __future__ import annotations

import os
import re
from typing import Any, Iterable, Optional

import sqlglot
from sqlglot import exp

from models.operation_schema import SQLValidationResult


ALLOWED_TABLES: set[str] = {
    "users",
    "rides",
    "payments",
    "ratings",
    "vehicles",
}

PRIMARY_KEY_COLUMNS: dict[str, set[str]] = {
    "users": {"user_id"},
    "vehicles": {"vehicle_id"},
    "rides": {"ride_id"},
    "payments": {"payment_id"},
    "ratings": {"rating_id"},
}

MUTATION_TYPES = (
    exp.Insert,
    exp.Update,
    exp.Delete,
)

# Forbidden statements/expressions anywhere in AST
FORBIDDEN_EXPRESSIONS = tuple(
    cls
    for cls in (
        getattr(exp, "Create", None),
        getattr(exp, "Drop", None),
        getattr(exp, "Alter", None),
        getattr(exp, "TruncateTable", None),
        getattr(exp, "Command", None),
        getattr(exp, "Transaction", None),
        getattr(exp, "Commit", None),
        getattr(exp, "Rollback", None),
        getattr(exp, "Grant", None),
        getattr(exp, "Merge", None),
        getattr(exp, "Set", None),
        getattr(exp, "Lock", None),
        getattr(exp, "Copy", None),
    )
    if cls is not None
)

# Logical/operator nodes that subclass exp.Func in sqlglot's hierarchy and are structural, not SQL functions
STRUCTURAL_LOGIC_NODES = (
    exp.And,
    exp.Or,
    exp.Not,
    exp.EQ,
    exp.NEQ,
    exp.GT,
    exp.GTE,
    exp.LT,
    exp.LTE,
    exp.In,
    exp.Is,
    exp.Like,
    exp.ILike,
    exp.Between,
    exp.Add,
    exp.Sub,
    exp.Mul,
    exp.Div,
    exp.Mod,
    exp.Neg,
    exp.Paren,
    exp.Exists,
    exp.Case,
    exp.If,
    exp.Coalesce,
    exp.Nullif,
    exp.Cast,
    exp.TryCast,
)

# Explicitly approved immutable/safe built-in SQL function AST nodes for mutations
ALLOWED_MUTATION_BUILTIN_FUNCS = (
    exp.Lower,
    exp.Upper,
    exp.Trim,
    exp.Length,
    exp.Substring,
    exp.Abs,
    exp.Round,
    exp.Floor,
    exp.Ceil,
    exp.Count,
    exp.Sum,
    exp.Avg,
    exp.Min,
    exp.Max,
    exp.Concat,
)

FORBIDDEN_FUNCTION_NAMES = {
    "pg_sleep",
    "pg_read_file",
    "pg_read_binary_file",
    "pg_ls_dir",
    "pg_stat_file",
    "dblink",
    "dblink_exec",
    "lo_import",
    "lo_export",
    "query_to_xml",
    "set_config",
    "current_setting",
    "pg_terminate_backend",
    "pg_cancel_backend",
    "record_execution_receipt",
    "check_execution_receipt",
    "random",
    "setseed",
    "clock_timestamp",
    "timeofday",
    "statement_timestamp",
    "transaction_timestamp",
    "now",
    "txid_current",
    "pg_current_xact_id",
    "nextval",
    "setval",
    "currval",
    "lastval",
    "gen_random_uuid",
    "uuid_generate_v4",
}

FORBIDDEN_SCHEMAS = {"governance", "pg_catalog", "information_schema", "pg_temp"}

# Allowed built-in pg_proc names when verifying against live pg_proc metadata
ALLOWED_PG_PROC_NAMES = {
    "lower",
    "upper",
    "btrim",
    "ltrim",
    "rtrim",
    "length",
    "char_length",
    "character_length",
    "substring",
    "substr",
    "abs",
    "round",
    "floor",
    "ceil",
    "ceiling",
    "coalesce",
    "nullif",
    "count",
    "sum",
    "avg",
    "min",
    "max",
    "concat",
}


def _get_max_affected_rows() -> int:
    try:
        raw = int(os.getenv("MAX_AFFECTED_ROWS", "100"))
    except ValueError:
        raw = 100
    return max(1, min(raw, 500))


class SQLGuard:
    """
    Deterministic AST guard for PostgreSQL analytics (SELECT) and controlled
    database mutations (INSERT, UPDATE, DELETE).

    This is a deterministic policy layer complementing PostgreSQL role isolation,
    AST preview compilation, backend approval verification, and transactional limits.
    """

    def __init__(self, allowed_tables: Optional[Iterable[str]] = None):
        self._explicit_allowed_tables = allowed_tables is not None
        self.allowed_tables = {t.lower() for t in (allowed_tables or ALLOWED_TABLES)}

    @staticmethod
    def get_target_table(statement: exp.Expression) -> Optional[str]:
        if isinstance(statement, exp.Insert):
            target = statement.this
            if isinstance(target, exp.Schema):
                target = target.this
        elif isinstance(statement, (exp.Update, exp.Delete)):
            target = statement.this
        else:
            return None

        if isinstance(target, exp.Table):
            return target.name.lower()
        return None

    @staticmethod
    def _collect_cte_names(statement: exp.Expression) -> set[str]:
        ctes = set()
        for cte in statement.find_all(exp.CTE):
            alias = cte.alias_or_name
            if alias:
                ctes.add(alias.lower())
        return ctes

    @staticmethod
    def _validate_functions(
        statement: exp.Expression,
        operation: str,
        schema_metadata: Optional[dict[str, Any]] = None,
    ) -> Optional[str]:
        # Block schema-qualified function calls such as governance.record_execution_receipt(...)
        for dot in statement.find_all(exp.Dot):
            if isinstance(dot.expression, (exp.Func, exp.Anonymous)):
                return f"Schema-qualified or dotted function calls are forbidden: {dot.sql(dialect='postgres')}"

        pg_proc_map = (schema_metadata or {}).get("pg_proc_builtins", {})

        for fn in statement.find_all(exp.Func):
            if isinstance(fn, STRUCTURAL_LOGIC_NODES):
                continue

            fn_name = (getattr(fn, "name", None) or fn.sql_name() or "").lower()

            if isinstance(fn, exp.Anonymous):
                raw_name = str(fn.this or "").lower()
                if operation == "SELECT":
                    if raw_name in FORBIDDEN_FUNCTION_NAMES:
                        return f"Forbidden SQL function detected: {raw_name}"
                    continue
                return f"Unrecognized or user-defined function is not permitted in mutations: {raw_name}"

            if fn_name in FORBIDDEN_FUNCTION_NAMES:
                return f"Forbidden or volatile SQL function detected: {fn_name}"

            if operation != "SELECT":
                if not isinstance(fn, ALLOWED_MUTATION_BUILTIN_FUNCS):
                    return f"Disallowed SQL function in mutation statement: {type(fn).__name__} ({fn_name})"

                # When live pg_proc metadata is supplied, verify built-in non-volatile non-SECURITY-DEFINER
                if pg_proc_map:
                    proc_info = pg_proc_map.get(fn_name)
                    if not proc_info:
                        return f"Function '{fn_name}' is not verified in pg_catalog.pg_proc allowlist."
                    if proc_info.get("prosecdef"):
                        return f"SECURITY DEFINER function '{fn_name}' is forbidden."
                    if proc_info.get("provolatile") == "v":
                        return f"Volatile function '{fn_name}' is forbidden in mutations."
                    if proc_info.get("pronamespace") != "pg_catalog":
                        return f"Non-builtin function schema '{proc_info.get('pronamespace')}' is forbidden."

        return None

    @staticmethod
    def _extract_placeholder_names(statement: exp.Expression) -> tuple[list[str], Optional[str]]:
        names: list[str] = []
        seen: set[str] = set()
        for ph in statement.find_all(exp.Placeholder):
            # Named psycopg2 placeholder %(name)s -> ph.this is Identifier(this='name')
            if ph.this is None:
                return [], "Positional '%s' placeholders are not allowed; use named %(param)s placeholders."
            name = ph.this.name if isinstance(ph.this, exp.Identifier) else str(ph.this)
            if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
                return [], f"Invalid parameter placeholder name: {name}"
            if name not in seen:
                seen.add(name)
                names.append(name)
        return names, None

    @staticmethod
    def _has_bare_percent_s(sql_text: str) -> bool:
        # Reject positional %s (not preceded by closing paren of %(name)s? Actually psycopg2 %(name)s ends in )s)
        cleaned = re.sub(r"%\([A-Za-z_][A-Za-z0-9_]*\)s", "", sql_text)
        return "%s" in cleaned

    @staticmethod
    def _is_column_in_expr(expr: exp.Expression) -> bool:
        return any(True for _ in expr.find_all(exp.Column))

    @staticmethod
    def _is_allowed_value_expr(expr: exp.Expression, allow_column_math: bool = False) -> bool:
        """
        Validate RHS / value expressions in mutations:
        require named %(param)s placeholders (or NULL literal / safe column arithmetic when permitted).
        """
        if isinstance(expr, exp.Placeholder):
            return True
        if isinstance(expr, exp.Null):
            return True
        if isinstance(expr, exp.Cast):
            return SQLGuard._is_allowed_value_expr(expr.this, allow_column_math=allow_column_math)
        if allow_column_math:
            # e.g., SET fare = fare * 1.10 or SET fare = fare * %(multiplier)s
            if isinstance(expr, (exp.Column, exp.Placeholder, exp.Literal)):
                return True
            if isinstance(expr, (exp.Mul, exp.Div, exp.Add, exp.Sub, exp.Paren, exp.Round, exp.Abs, exp.Coalesce)):
                children = [c for c in expr.args.values() if isinstance(c, exp.Expression)]
                if isinstance(expr, exp.Coalesce):
                    children = list(expr.expressions) + ([expr.this] if isinstance(expr.this, exp.Expression) else [])
                return all(SQLGuard._is_allowed_value_expr(c, allow_column_math=True) for c in children)
        return False

    @staticmethod
    def _unwrap_where_column(expr: exp.Expression) -> Optional[exp.Column]:
        """Return underlying Column if expr is a Column or safe string normalization (LOWER/UPPER/TRIM) of one."""
        cur = expr
        while isinstance(cur, (exp.Paren, exp.Lower, exp.Upper, exp.Trim)):
            cur = cur.this
        return cur if isinstance(cur, exp.Column) else None

    @staticmethod
    def _is_where_param_expr(expr: exp.Expression) -> bool:
        """Return True if expr is a named %(param)s placeholder wrapped only in safe casts/normalizers."""
        cur = expr
        while isinstance(cur, (exp.Paren, exp.Cast, exp.Lower, exp.Upper, exp.Trim)):
            cur = cur.this
        return isinstance(cur, exp.Placeholder)

    @classmethod
    def _validate_restrictive_where(
        cls,
        where_expr: exp.Expression,
        target_table: str,
        table_aliases: dict[str, str],
    ) -> Optional[str]:
        """
        Restrictive mutation predicate policy (does not claim general first-order tautology decidability):
        - Rejects missing/constant-only predicates
        - Rejects top-level OR and nested OR branches outside simple IN(...)
        - Rejects self-comparisons like col = col
        - Requires conjunctions (AND) referencing at least one column of target_table
        """
        inner = where_expr.this if isinstance(where_expr, exp.Where) else where_expr
        if inner is None:
            return "UPDATE/DELETE requires a WHERE clause."

        # Unwrap top-level parens
        while isinstance(inner, exp.Paren):
            inner = inner.this

        if not cls._is_column_in_expr(inner):
            return "Constant-only WHERE predicates are forbidden in mutations."

        # Reject OR anywhere in mutation WHERE predicates for v1 safety
        if any(True for _ in inner.find_all(exp.Or)) or isinstance(inner, exp.Or):
            return "OR predicates are disallowed in mutation WHERE clauses; use explicit conjunctive (AND) or IN filters."

        # Collect conjuncts
        conjuncts: list[exp.Expression] = []

        def _split_and(node: exp.Expression) -> None:
            while isinstance(node, exp.Paren):
                node = node.this
            if isinstance(node, exp.And):
                _split_and(node.this)
                _split_and(node.expression)
            else:
                conjuncts.append(node)

        _split_and(inner)

        has_target_col_predicate = False
        has_value_filter = False

        for pred in conjuncts:
            if not cls._is_column_in_expr(pred):
                return f"Constant-only sub-predicate is forbidden: {pred.sql(dialect='postgres')}"

            # Check self-comparison (col = col, LOWER(col) = LOWER(col))
            if isinstance(pred, (exp.EQ, exp.NEQ, exp.GT, exp.GTE, exp.LT, exp.LTE)):
                left, right = pred.this, pred.expression
                left_col = cls._unwrap_where_column(left)
                right_col = cls._unwrap_where_column(right)
                if left_col is not None and right_col is not None:
                    if left_col.sql(dialect="postgres").lower() == right_col.sql(dialect="postgres").lower():
                        return f"Self-referential column comparison is forbidden: {pred.sql(dialect='postgres')}"
                    # Both sides are columns -> join condition
                    for col in (left_col, right_col):
                        t_ref = table_aliases.get((col.table or "").lower(), target_table if not col.table else "")
                        if t_ref == target_table:
                            has_target_col_predicate = True
                elif left_col is not None and cls._is_where_param_expr(right):
                    t_ref = table_aliases.get((left_col.table or "").lower(), target_table if not left_col.table else "")
                    if t_ref == target_table:
                        has_target_col_predicate = True
                    has_value_filter = True
                elif right_col is not None and cls._is_where_param_expr(left):
                    t_ref = table_aliases.get((right_col.table or "").lower(), target_table if not right_col.table else "")
                    if t_ref == target_table:
                        has_target_col_predicate = True
                    has_value_filter = True
                else:
                    return (
                        f"Filter values in WHERE must use named %(param)s placeholders: "
                        f"{pred.sql(dialect='postgres')}"
                    )

            elif isinstance(pred, exp.In):
                col_part = cls._unwrap_where_column(pred.this)
                if col_part is None:
                    return f"Unsupported IN predicate left-hand side: {pred.sql(dialect='postgres')}"
                t_ref = table_aliases.get((col_part.table or "").lower(), target_table if not col_part.table else "")
                if t_ref == target_table:
                    has_target_col_predicate = True
                if pred.args.get("query") is not None:
                    return "Subquery IN (...) predicates are not allowed in mutation WHERE clauses."
                exprs = pred.expressions or []
                if not exprs or len(exprs) > _get_max_affected_rows():
                    return "IN predicate list must be non-empty and bounded by MAX_AFFECTED_ROWS."
                if not all(cls._is_where_param_expr(e) for e in exprs):
                    return "All IN predicate values must use named %(param)s placeholders."
                has_value_filter = True

            elif isinstance(pred, exp.Is):
                # Allow col IS NULL / col IS NOT NULL (wrapped in exp.Not)
                if not isinstance(pred.this, exp.Column) or not isinstance(pred.expression, exp.Null):
                    return f"Unsupported IS predicate in WHERE: {pred.sql(dialect='postgres')}"
                t_ref = table_aliases.get((pred.this.table or "").lower(), target_table if not pred.this.table else "")
                if t_ref == target_table:
                    has_target_col_predicate = True
                has_value_filter = True

            elif isinstance(pred, exp.Not) and isinstance(pred.this, exp.Is):
                is_expr = pred.this
                if not isinstance(is_expr.this, exp.Column) or not isinstance(is_expr.expression, exp.Null):
                    return f"Unsupported NOT IS predicate in WHERE: {pred.sql(dialect='postgres')}"
                t_ref = table_aliases.get((is_expr.this.table or "").lower(), target_table if not is_expr.this.table else "")
                if t_ref == target_table:
                    has_target_col_predicate = True
                has_value_filter = True

            elif isinstance(pred, (exp.Like, exp.ILike)):
                col_part = cls._unwrap_where_column(pred.this)
                if col_part is None or not cls._is_where_param_expr(pred.expression):
                    return "LIKE/ILIKE predicate must compare a column to a %(param)s placeholder."
                t_ref = table_aliases.get((col_part.table or "").lower(), target_table if not col_part.table else "")
                if t_ref == target_table:
                    has_target_col_predicate = True
                has_value_filter = True

            else:
                return f"Unsupported predicate pattern in mutation WHERE clause: {pred.sql(dialect='postgres')}"

        if not has_target_col_predicate:
            return "Mutation WHERE clause must reference at least one column of the target table."
        if not has_value_filter:
            return "Mutation WHERE clause must include at least one restrictive filter predicate (not join keys alone)."
        return None

    @staticmethod
    def _validate_joins_no_outer(statement: exp.Expression) -> Optional[str]:
        for join in statement.find_all(exp.Join):
            side = (join.side or "").upper()
            kind = (join.kind or "").upper()
            if side in {"LEFT", "RIGHT", "FULL"} or kind in {"OUTER", "CROSS", "NATURAL"}:
                return f"Unsupported join type '{side or kind}' in mutation statement; only explicit INNER JOIN is permitted."
            if join.args.get("on") is None and not join.args.get("using"):
                return "Every JOIN in a mutation statement must have an explicit ON condition."
        return None

    def validate(
        self,
        query: str,
        expected_operation: Optional[str] = "SELECT",
        schema_metadata: Optional[dict[str, Any]] = None,
        parameters: Optional[dict[str, Any]] = None,
    ) -> SQLValidationResult:
        """
        Validate a single PostgreSQL statement.
        Defaults to `expected_operation="SELECT"` to preserve strict read-only
        guarantees for SQLAnalyst and existing tests.
        """
        if not query or not query.strip():
            return SQLValidationResult(is_safe=False, reason="SQL query is empty.")

        query = query.strip()
        if self._has_bare_percent_s(query):
            return SQLValidationResult(
                is_safe=False,
                reason="Positional '%s' placeholders are not allowed; use named %(param)s placeholders.",
            )

        try:
            statements = sqlglot.parse(query, read="postgres")
        except sqlglot.errors.ParseError as exc:
            return SQLValidationResult(is_safe=False, reason=f"SQL parse error: {exc}")

        if not statements or len(statements) != 1 or statements[0] is None:
            return SQLValidationResult(is_safe=False, reason="Exactly one SQL statement is required.")

        statement = statements[0]

        if isinstance(statement, exp.Select):
            operation = "SELECT"
        elif isinstance(statement, exp.Insert):
            operation = "INSERT"
        elif isinstance(statement, exp.Update):
            operation = "UPDATE"
        elif isinstance(statement, exp.Delete):
            operation = "DELETE"
        else:
            return SQLValidationResult(
                is_safe=False,
                reason=f"Unsupported or forbidden SQL statement: {type(statement).__name__}",
            )

        if expected_operation:
            exp_op = expected_operation.upper()
            if exp_op == "MUTATION":
                if operation not in ("INSERT", "UPDATE", "DELETE"):
                    return SQLValidationResult(
                        is_safe=False,
                        reason=f"Expected a mutation (INSERT/UPDATE/DELETE), detected {operation}.",
                    )
            elif operation != exp_op:
                return SQLValidationResult(
                    is_safe=False,
                    reason=f"Only {exp_op} statements are permitted here. Detected: {operation}",
                )

        # Walk AST for nested DML or DDL/admin/transaction statements
        for node in statement.walk():
            if node is statement:
                continue
            if isinstance(node, MUTATION_TYPES):
                return SQLValidationResult(is_safe=False, reason="Nested mutation statements are forbidden.")
            if FORBIDDEN_EXPRESSIONS and isinstance(node, FORBIDDEN_EXPRESSIONS):
                return SQLValidationResult(
                    is_safe=False,
                    reason=f"Forbidden SQL operation detected: {type(node).__name__}",
                )

        # Reject forbidden schema references anywhere
        for table in statement.find_all(exp.Table):
            db_part = (table.db or "").lower()
            cat_part = (table.catalog or "").lower()
            if cat_part or db_part in FORBIDDEN_SCHEMAS:
                return SQLValidationResult(
                    is_safe=False,
                    reason=f"Unauthorized schema/catalog reference: {table.sql(dialect='postgres')}",
                )
            if operation != "SELECT" and db_part and db_part != "public":
                return SQLValidationResult(
                    is_safe=False,
                    reason=f"Only 'public' or unqualified tables are allowed in mutations; got '{db_part}'.",
                )

        # Validate SQL functions (strict built-in allowlist for mutations, forbidden checks for SELECT)
        fn_err = self._validate_functions(statement, operation, schema_metadata=schema_metadata)
        if fn_err:
            return SQLValidationResult(is_safe=False, reason=fn_err)

        normalized_sql = statement.sql(dialect="postgres")

        # Read-only SELECT preserves backwards compatibility for existing analytics & tests
        if operation == "SELECT":
            return SQLValidationResult(
                is_safe=True,
                operation_type="SELECT",
                normalized_sql=normalized_sql,
                reason="SQL query is safe and permitted.",
            )

        # ======================== MUTATION POLICY ========================
        cte_names = self._collect_cte_names(statement)
        if cte_names:
            return SQLValidationResult(
                is_safe=False,
                reason="CTEs (WITH clauses) are not permitted in v1 mutation statements.",
            )

        effective_allowed_tables = (
            {t.lower() for t in schema_metadata["tables"].keys()}
            if (not self._explicit_allowed_tables and schema_metadata and schema_metadata.get("tables"))
            else self.allowed_tables
        )

        target_table = self.get_target_table(statement)
        if not target_table or target_table not in effective_allowed_tables:
            return SQLValidationResult(
                is_safe=False,
                reason=f"Target table '{target_table}' is missing or not in allowlist.",
            )

        referenced_tables: list[str] = []
        table_aliases: dict[str, str] = {}
        for tbl in statement.find_all(exp.Table):
            t_name = tbl.name.lower()
            if t_name not in effective_allowed_tables:
                return SQLValidationResult(is_safe=False, reason=f"Unauthorized table reference: '{t_name}'.")
            if t_name not in referenced_tables:
                referenced_tables.append(t_name)
            alias = (tbl.alias or t_name).lower()
            table_aliases[alias] = t_name
            table_aliases[t_name] = t_name

        source_tables = [t for t in referenced_tables if t != target_table]

        # Reject outer/cross joins in mutations
        join_err = self._validate_joins_no_outer(statement)
        if join_err:
            return SQLValidationResult(is_safe=False, reason=join_err)

        # Placeholders
        placeholder_names, ph_err = self._extract_placeholder_names(statement)
        if ph_err:
            return SQLValidationResult(is_safe=False, reason=ph_err)

        if parameters is not None:
            param_keys = set(parameters.keys())
            ph_set = set(placeholder_names)
            if param_keys != ph_set:
                missing = sorted(ph_set - param_keys)
                extra = sorted(param_keys - ph_set)
                return SQLValidationResult(
                    is_safe=False,
                    reason=f"Parameter mismatch (missing={missing}, unused={extra}).",
                )

        # Require RETURNING for auditing and verification
        if statement.args.get("returning") is None:
            return SQLValidationResult(
                is_safe=False,
                reason=f"{operation} statements must include a RETURNING clause for audit verification.",
            )

        # Live metadata helpers (if provided)
        tables_meta = (schema_metadata or {}).get("tables", {})
        target_meta = tables_meta.get(target_table, {})
        valid_columns = set(target_meta.get("columns", {}).keys()) if target_meta else set()
        pk_cols = set(target_meta.get("primary_keys", [])) or PRIMARY_KEY_COLUMNS.get(target_table, set())
        generated_cols = set(target_meta.get("generated_columns", []))

        touched_columns: list[str] = []
        uses_join = bool(source_tables) or any(True for _ in statement.find_all(exp.Join))

        if operation == "INSERT":
            if statement.args.get("conflict") is not None:
                return SQLValidationResult(
                    is_safe=False,
                    reason="ON CONFLICT (UPSERT) is explicitly unsupported in v1 mutations.",
                )
            schema_node = statement.this
            if not isinstance(schema_node, exp.Schema) or not schema_node.expressions:
                return SQLValidationResult(
                    is_safe=False,
                    reason="INSERT must specify an explicit target column list.",
                )
            insert_cols = [c.name.lower() for c in schema_node.expressions]
            if len(insert_cols) != len(set(insert_cols)):
                return SQLValidationResult(is_safe=False, reason="Duplicate columns in INSERT column list.")
            for col in insert_cols:
                if valid_columns and col not in valid_columns:
                    return SQLValidationResult(is_safe=False, reason=f"Unknown column '{col}' on '{target_table}'.")
                if col in generated_cols:
                    return SQLValidationResult(is_safe=False, reason=f"Cannot write to generated column '{col}'.")
            touched_columns = insert_cols

            source_expr = statement.args.get("expression")
            if isinstance(source_expr, exp.Values):
                tuples = list(source_expr.expressions or [])
                if not tuples:
                    return SQLValidationResult(is_safe=False, reason="INSERT VALUES must contain at least one row.")
                if len(tuples) > _get_max_affected_rows():
                    return SQLValidationResult(
                        is_safe=False,
                        reason=f"INSERT VALUES row count ({len(tuples)}) exceeds MAX_AFFECTED_ROWS ({_get_max_affected_rows()}).",
                    )
                for tup in tuples:
                    vals = list(tup.expressions or [])
                    if len(vals) != len(insert_cols):
                        return SQLValidationResult(
                            is_safe=False,
                            reason=f"INSERT column count ({len(insert_cols)}) does not match VALUES count ({len(vals)}).",
                        )
                    for val in vals:
                        if not self._is_allowed_value_expr(val, allow_column_math=False):
                            return SQLValidationResult(
                                is_safe=False,
                                reason=f"INSERT VALUES entries must be named %(param)s placeholders or NULL; got: {val.sql(dialect='postgres')}",
                            )
            elif isinstance(source_expr, exp.Select):
                proj = list(source_expr.expressions or [])
                if any(isinstance(p, exp.Star) for p in proj):
                    return SQLValidationResult(is_safe=False, reason="SELECT * is not allowed inside INSERT ... SELECT.")
                if len(proj) != len(insert_cols):
                    return SQLValidationResult(
                        is_safe=False,
                        reason=f"INSERT column count ({len(insert_cols)}) does not match SELECT projection count ({len(proj)}).",
                    )
                uses_join = uses_join or any(True for _ in source_expr.find_all(exp.Join))
            else:
                return SQLValidationResult(
                    is_safe=False,
                    reason="INSERT source must be VALUES (...) or a validated SELECT query.",
                )

        elif operation == "UPDATE":
            if statement.args.get("from_") is not None:
                uses_join = True
            set_exprs = list(statement.expressions or [])
            if not set_exprs:
                return SQLValidationResult(is_safe=False, reason="UPDATE must specify at least one SET assignment.")
            for assign in set_exprs:
                if not isinstance(assign, exp.EQ) or not isinstance(assign.this, exp.Column):
                    return SQLValidationResult(is_safe=False, reason="Invalid SET assignment in UPDATE.")
                col_name = assign.this.name.lower()
                if col_name in pk_cols:
                    return SQLValidationResult(
                        is_safe=False,
                        reason=f"Modifying primary key column '{col_name}' is forbidden.",
                    )
                if col_name in generated_cols:
                    return SQLValidationResult(
                        is_safe=False,
                        reason=f"Modifying generated column '{col_name}' is forbidden.",
                    )
                if valid_columns and col_name not in valid_columns:
                    return SQLValidationResult(is_safe=False, reason=f"Unknown column '{col_name}' on '{target_table}'.")
                if not self._is_allowed_value_expr(assign.expression, allow_column_math=True):
                    return SQLValidationResult(
                        is_safe=False,
                        reason=f"UPDATE SET value must use named %(param)s placeholders or safe arithmetic: {assign.sql(dialect='postgres')}",
                    )
                touched_columns.append(col_name)

            where_err = self._validate_restrictive_where(statement.args.get("where"), target_table, table_aliases)
            if where_err:
                return SQLValidationResult(is_safe=False, reason=where_err)

        elif operation == "DELETE":
            if statement.args.get("using") is not None:
                uses_join = True
            where_err = self._validate_restrictive_where(statement.args.get("where"), target_table, table_aliases)
            if where_err:
                return SQLValidationResult(is_safe=False, reason=where_err)

        return SQLValidationResult(
            is_safe=True,
            operation_type=operation,
            target_table=target_table,
            normalized_sql=normalized_sql,
            referenced_tables=referenced_tables,
            source_tables=source_tables,
            touched_columns=touched_columns,
            placeholder_names=placeholder_names,
            uses_join=uses_join,
            reason="SQL validation passed.",
        )
