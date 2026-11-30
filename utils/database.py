from __future__ import annotations

import logging
import os
import time
from datetime import date, datetime
from decimal import Decimal
from typing import Any, Dict, Optional
from uuid import UUID

import psycopg2
from dotenv import load_dotenv

load_dotenv()

logger = logging.getLogger(__name__)


def _resolve_role_config(prefix: str, fallback_to_legacy: bool = False) -> Dict[str, Any]:
    """
    Resolve PostgreSQL connection settings for a dedicated role prefix
    (e.g. DB_READ_, DB_WRITE_, DB_DELETE_, DB_RECONCILE_).

    On Windows, bare os.getenv('USER') can collide with OS environment variables
    when .env does not define it; DB_READ_USER always takes precedence.
    """
    host = os.getenv(f"{prefix}HOST")
    port = os.getenv(f"{prefix}PORT")
    dbname = os.getenv(f"{prefix}DATABASE")
    user = os.getenv(f"{prefix}USER")
    password = os.getenv(f"{prefix}PASSWORD")

    if fallback_to_legacy:
        host = host or os.getenv("HOST", "localhost")
        port = port or os.getenv("PORT", "5432")
        dbname = dbname or os.getenv("DATABASE", "postgres")
        if not user:
            legacy_user = os.getenv("USER")
            win_user = os.getenv("USERNAME")
            if legacy_user and win_user and legacy_user == win_user:
                logger.warning(
                    "DB_READ_USER is unset and USER matches Windows USERNAME (%s). "
                    "Set DB_READ_USER explicitly in .env.",
                    win_user,
                )
            user = legacy_user
        password = password if password is not None else os.getenv("PASSWORD")
    else:
        host = host or os.getenv("HOST", "localhost")
        port = port or os.getenv("PORT", "5432")
        dbname = dbname or os.getenv("DATABASE", "postgres")

    if not user or password is None:
        raise RuntimeError(
            f"Missing PostgreSQL credentials for prefix '{prefix}'. "
            f"Configure {prefix}USER and {prefix}PASSWORD in .env."
        )

    return {
        "host": host,
        "port": int(port or 5432),
        "dbname": dbname,
        "user": user,
        "password": password,
    }


def get_reader_connection():
    """Return a read-only role connection (sql_agent_reader)."""
    cfg = _resolve_role_config("DB_READ_", fallback_to_legacy=True)
    return psycopg2.connect(**cfg, connect_timeout=5, application_name="sql-agent-reader")


def get_writer_connection():
    """Return a writer role connection (sql_agent_writer: INSERT + column-scoped UPDATE)."""
    cfg = _resolve_role_config("DB_WRITE_", fallback_to_legacy=False)
    return psycopg2.connect(**cfg, connect_timeout=5, application_name="sql-agent-writer")


def get_deleter_connection():
    """Return a deleter role connection (sql_agent_deleter: SELECT + DELETE)."""
    cfg = _resolve_role_config("DB_DELETE_", fallback_to_legacy=False)
    return psycopg2.connect(**cfg, connect_timeout=5, application_name="sql-agent-deleter")


def get_reconciler_connection():
    """
    Return the dedicated reconciler role connection (sql_agent_reconciler)
    for governance.check_execution_receipt() and advisory-lock fencing.
    """
    cfg = _resolve_role_config("DB_RECONCILE_", fallback_to_legacy=False)
    return psycopg2.connect(**cfg, connect_timeout=5, application_name="sql-agent-reconciler")


_FK_ACTION_MAP = {
    "a": "NO ACTION",
    "r": "RESTRICT",
    "c": "CASCADE",
    "n": "SET NULL",
    "d": "SET DEFAULT",
}


class DatabaseUtil:
    """
    Database utility for PostgreSQL schema extraction and read-only query execution.
    Enforces transaction-level read-only mode and execution timeouts.
    """

    def __init__(self, db_config: Optional[Dict[str, Any]] = None):
        self.db_config = db_config

    def get_connection(self):
        """Create a fresh database connection with a 10s connect timeout."""
        try:
            if self.db_config is None:
                return get_reader_connection()
            return psycopg2.connect(**self.db_config, connect_timeout=10)
        except Exception as e:
            raise RuntimeError(f"Failed to connect to PostgreSQL database: {e}") from e

    def schema_details(self, schema_name: str = "public") -> str:
        """
        Fetch schema metadata (tables, columns, types, and sample data)
        for the given schema.
        """
        connection = None
        cursor = None
        schema_info_context = f"Database Schema: {schema_name}\n"

        try:
            connection = self.get_connection()
            cursor = connection.cursor()

            cursor.execute(
                "SELECT table_name FROM information_schema.tables "
                "WHERE table_schema = %s AND table_type = 'BASE TABLE' ORDER BY table_name;",
                (schema_name,),
            )
            tables_list = cursor.fetchall()

            if not tables_list:
                return f"No tables found in schema '{schema_name}'."

            for (table_name,) in tables_list:
                schema_info_context += f"\nTable: {table_name}\n"

                cursor.execute(
                    "SELECT column_name, data_type FROM information_schema.columns "
                    "WHERE table_schema = %s AND table_name = %s ORDER BY ordinal_position;",
                    (schema_name, table_name),
                )
                for column_name, data_type in cursor.fetchall():
                    schema_info_context += f"  Column: {column_name}, Data Type: {data_type}\n"

                try:
                    cursor.execute(f'SELECT * FROM "{schema_name}"."{table_name}" LIMIT 5;')
                    sample_data = cursor.fetchall()
                    schema_info_context += "  Sample Data:\n"
                    for row in sample_data:
                        schema_info_context += f"    {row}\n"
                except Exception as sample_err:
                    schema_info_context += f"  Sample Data unavailable: {sample_err}\n"

            return schema_info_context

        except Exception as e:
            error_msg = f"Error fetching schema details: {e}"
            print(error_msg)
            return error_msg

        finally:
            if cursor:
                cursor.close()
            if connection:
                connection.close()

    def get_mutation_metadata(self, schema_name: str = "public") -> Dict[str, Any]:
        """
        Introspect detailed PostgreSQL metadata required for safe mutation planning,
        SQLGuard validation, FK/trigger gating, and AST preview compilation.
        """
        conn = None
        try:
            conn = self.get_connection()
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY;")
                cur.execute("SET LOCAL statement_timeout = '5s';")

                # 1. Columns (including nullability, defaults, generated)
                cur.execute(
                    """
                    SELECT table_name, column_name, data_type, udt_name,
                           is_nullable, column_default, is_generated, ordinal_position
                    FROM information_schema.columns
                    WHERE table_schema = %s
                    ORDER BY table_name, ordinal_position;
                    """,
                    (schema_name,),
                )
                tables: Dict[str, Dict[str, Any]] = {}
                for tbl, col, dtype, udt, nullable, default, is_gen, pos in cur.fetchall():
                    t_key = tbl.lower()
                    t_entry = tables.setdefault(
                        t_key,
                        {
                            "columns": {},
                            "not_null_no_default": [],
                            "generated_columns": [],
                            "primary_keys": [],
                            "unique_constraints": [],
                            "foreign_keys": [],
                            "referenced_by": [],
                            "enabled_triggers": [],
                        },
                    )
                    c_key = col.lower()
                    t_entry["columns"][c_key] = {
                        "data_type": dtype,
                        "udt_name": udt,
                        "is_nullable": nullable == "YES",
                        "column_default": default,
                        "is_generated": (is_gen or "NEVER").upper() != "NEVER",
                        "ordinal_position": pos,
                    }
                    if nullable == "NO" and default is None and (is_gen or "NEVER").upper() == "NEVER":
                        t_entry["not_null_no_default"].append(c_key)
                    if (is_gen or "NEVER").upper() != "NEVER":
                        t_entry["generated_columns"].append(c_key)

                # 2. Primary keys & unique constraints from pg_constraint
                cur.execute(
                    """
                    SELECT cls.relname, con.conname, con.contype,
                           ARRAY(
                               SELECT att.attname
                               FROM unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord)
                               JOIN pg_catalog.pg_attribute att
                                 ON att.attrelid = con.conrelid AND att.attnum = k.attnum
                               ORDER BY k.ord
                           ) AS cols
                    FROM pg_catalog.pg_constraint con
                    JOIN pg_catalog.pg_class cls ON cls.oid = con.conrelid
                    JOIN pg_catalog.pg_namespace ns ON ns.oid = cls.relnamespace
                    WHERE ns.nspname = %s AND con.contype IN ('p', 'u')
                    ORDER BY cls.relname, con.conname;
                    """,
                    (schema_name,),
                )
                for relname, conname, contype, cols in cur.fetchall():
                    t_key = relname.lower()
                    if t_key not in tables:
                        continue
                    col_list = [c.lower() for c in (cols or [])]
                    if contype == "p":
                        tables[t_key]["primary_keys"] = col_list
                    elif contype == "u":
                        tables[t_key]["unique_constraints"].append(
                            {"constraint_name": conname, "columns": col_list}
                        )

                # 3. Foreign keys (including composite, deferrable, actions, unique-referenced)
                cur.execute(
                    """
                    SELECT con.conname,
                           src_cls.relname AS source_table,
                           ARRAY(
                               SELECT att.attname
                               FROM unnest(con.conkey) WITH ORDINALITY AS k(attnum, ord)
                               JOIN pg_catalog.pg_attribute att
                                 ON att.attrelid = con.conrelid AND att.attnum = k.attnum
                               ORDER BY k.ord
                           ) AS source_columns,
                           tgt_cls.relname AS target_table,
                           ARRAY(
                               SELECT att.attname
                               FROM unnest(con.confkey) WITH ORDINALITY AS k(attnum, ord)
                               JOIN pg_catalog.pg_attribute att
                                 ON att.attrelid = con.confrelid AND att.attnum = k.attnum
                               ORDER BY k.ord
                           ) AS target_columns,
                           con.confdeltype,
                           con.confupdtype,
                           con.condeferrable,
                           con.condeferred
                    FROM pg_catalog.pg_constraint con
                    JOIN pg_catalog.pg_class src_cls ON src_cls.oid = con.conrelid
                    JOIN pg_catalog.pg_namespace src_ns ON src_ns.oid = src_cls.relnamespace
                    JOIN pg_catalog.pg_class tgt_cls ON tgt_cls.oid = con.confrelid
                    WHERE src_ns.nspname = %s AND con.contype = 'f'
                    ORDER BY src_cls.relname, con.conname;
                    """,
                    (schema_name,),
                )
                for (
                    conname,
                    src_tbl,
                    src_cols,
                    tgt_tbl,
                    tgt_cols,
                    deltype,
                    updtype,
                    deferrable,
                    deferred,
                ) in cur.fetchall():
                    fk_info = {
                        "constraint_name": conname,
                        "source_table": src_tbl.lower(),
                        "source_columns": [c.lower() for c in (src_cols or [])],
                        "target_table": tgt_tbl.lower(),
                        "target_columns": [c.lower() for c in (tgt_cols or [])],
                        "delete_rule": _FK_ACTION_MAP.get(deltype, "NO ACTION"),
                        "update_rule": _FK_ACTION_MAP.get(updtype, "NO ACTION"),
                        "condeferrable": bool(deferrable),
                        "condeferred": bool(deferred),
                    }
                    if src_tbl.lower() in tables:
                        tables[src_tbl.lower()]["foreign_keys"].append(fk_info)
                    if tgt_tbl.lower() in tables:
                        tables[tgt_tbl.lower()]["referenced_by"].append(fk_info)

                # 4. Enabled user-defined triggers
                cur.execute(
                    """
                    SELECT cls.relname, trg.tgname, trg.tgenabled
                    FROM pg_catalog.pg_trigger trg
                    JOIN pg_catalog.pg_class cls ON cls.oid = trg.tgrelid
                    JOIN pg_catalog.pg_namespace ns ON ns.oid = cls.relnamespace
                    WHERE ns.nspname = %s
                      AND NOT trg.tgisinternal
                      AND trg.tgenabled <> 'D'
                    ORDER BY cls.relname, trg.tgname;
                    """,
                    (schema_name,),
                )
                for relname, tgname, tgenabled in cur.fetchall():
                    t_key = relname.lower()
                    if t_key in tables:
                        tables[t_key]["enabled_triggers"].append(
                            {"trigger_name": tgname, "enabled_mode": tgenabled}
                        )

                # 5. Built-in pg_proc metadata for allowlisted functions
                cur.execute(
                    """
                    SELECT p.proname, ns.nspname, p.provolatile, p.prosecdef
                    FROM pg_catalog.pg_proc p
                    JOIN pg_catalog.pg_namespace ns ON ns.oid = p.pronamespace
                    WHERE ns.nspname = 'pg_catalog'
                      AND p.proname = ANY(%s);
                    """,
                    (
                        [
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
                        ],
                    ),
                )
                pg_proc_builtins: Dict[str, Dict[str, Any]] = {}
                for proname, nspname, provolatile, prosecdef in cur.fetchall():
                    # If overloaded, preserve strictest volatility (v > s > i)
                    existing = pg_proc_builtins.get(proname.lower())
                    if existing and existing.get("provolatile") == "v":
                        continue
                    pg_proc_builtins[proname.lower()] = {
                        "pronamespace": nspname,
                        "provolatile": provolatile,
                        "prosecdef": bool(prosecdef),
                    }

            prompt_lines = [f"Database Schema: {schema_name}"]
            for t_name, info in sorted(tables.items()):
                prompt_lines.append(
                    f"\nTable: {t_name} (PK: {info['primary_keys']}, "
                    f"Required NOT NULL without default: {info['not_null_no_default']})"
                )
                for c_name, c_meta in info["columns"].items():
                    req_tag = "NOT NULL" if not c_meta["is_nullable"] else "NULL"
                    def_tag = f" DEFAULT {c_meta['column_default']}" if c_meta["column_default"] else ""
                    prompt_lines.append(f"  - {c_name}: {c_meta['data_type']} ({req_tag}{def_tag})")
                if info["foreign_keys"]:
                    for fk in info["foreign_keys"]:
                        prompt_lines.append(
                            f"  FK {fk['source_columns']} -> {fk['target_table']}{fk['target_columns']} "
                            f"[ON DELETE {fk['delete_rule']}]"
                        )

            return {
                "schema_name": schema_name,
                "tables": tables,
                "pg_proc_builtins": pg_proc_builtins,
                "prompt_context": "\n".join(prompt_lines),
            }
        finally:
            if conn:
                conn.rollback()
                conn.close()

    def execute_sql(self, query: str) -> str:
        """
        Execute an already-validated SQL query using
        transaction-level read-only mode and timeouts.
        """
        connection = None
        try:
            connection = self.get_connection()
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY;")
                cursor.execute("SET LOCAL statement_timeout = '10s';")
                cursor.execute("SET LOCAL idle_in_transaction_session_timeout = '15s';")

                cursor.execute(query)

                if cursor.description:
                    columns = [desc[0] for desc in cursor.description]
                    rows = cursor.fetchmany(1000)

                    if not rows:
                        return "Query executed successfully. Result: 0 rows returned."

                    row_strs = [" | ".join(str(val) for val in row) for row in rows]
                    return f"Columns: {columns}\nRows ({len(rows)} returned):\n" + "\n".join(row_strs)
                return "Query executed successfully with no returned rows."

        except Exception as e:
            error_msg = f"Database query execution failed: {e}"
            print(error_msg)
            return f"Error: {error_msg}"

        finally:
            if connection:
                connection.close()

    def execute_select(self, query: str) -> str:
        """Alias for execute_sql for backwards compatibility."""
        return self.execute_sql(query)

    @staticmethod
    def _json_safe(value: Any) -> Any:
        if isinstance(value, (datetime, date)):
            return value.isoformat()
        if isinstance(value, Decimal):
            return float(value)
        if isinstance(value, UUID):
            return str(value)
        if isinstance(value, (bytes, bytearray, memoryview)):
            return bytes(value).hex()
        return value

    def execute_sql_structured(self, query: str, max_rows: int = 1000) -> Dict[str, Any]:
        """
        Execute an already-validated read-only SQL query and return structured JSON-safe
        columns, rows, row_count, truncated flag, and execution_time_ms.
        """
        connection = None
        start = time.perf_counter()
        try:
            connection = self.get_connection()
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY;")
                cursor.execute("SET LOCAL statement_timeout = '10s';")
                cursor.execute("SET LOCAL idle_in_transaction_session_timeout = '15s';")
                cursor.execute(query)

                elapsed_ms = round((time.perf_counter() - start) * 1000, 2)
                if not cursor.description:
                    return {
                        "columns": [],
                        "rows": [],
                        "row_count": 0,
                        "truncated": False,
                        "execution_time_ms": elapsed_ms,
                    }

                columns = [desc[0] for desc in cursor.description]
                fetched = cursor.fetchmany(max_rows + 1)
                truncated = len(fetched) > max_rows
                rows_slice = fetched[:max_rows]
                rows = [
                    {col: self._json_safe(val) for col, val in zip(columns, row)}
                    for row in rows_slice
                ]
                return {
                    "columns": columns,
                    "rows": rows,
                    "row_count": len(rows),
                    "truncated": truncated,
                    "execution_time_ms": elapsed_ms,
                }
        finally:
            if connection:
                connection.rollback()
                connection.close()

    def list_schemas(self) -> list[str]:
        """List accessible user schemas excluding system and governance schemas."""
        conn = None
        try:
            conn = self.get_connection()
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY;")
                cur.execute("SET LOCAL statement_timeout = '5s';")
                cur.execute(
                    """
                    SELECT schema_name
                    FROM information_schema.schemata
                    WHERE schema_name NOT LIKE 'pg_%'
                      AND schema_name NOT IN ('information_schema', 'governance')
                    ORDER BY schema_name;
                    """
                )
                return [row[0] for row in cur.fetchall()]
        finally:
            if conn:
                conn.rollback()
                conn.close()

    def _validate_live_table(self, cur: Any, schema_name: str, table_name: str) -> str:
        cur.execute(
            """
            SELECT table_name
            FROM information_schema.tables
            WHERE table_schema = %s AND table_type = 'BASE TABLE' AND lower(table_name) = lower(%s);
            """,
            (schema_name, table_name),
        )
        row = cur.fetchone()
        if not row:
            raise ValueError(f"Table '{schema_name}.{table_name}' does not exist.")
        return row[0]

    def get_table_sample(self, table_name: str, schema_name: str = "public", limit: int = 25) -> Dict[str, Any]:
        """Return safely bounded sample rows for a verified base table."""
        safe_limit = max(1, min(int(limit), 100))
        conn = None
        try:
            conn = self.get_connection()
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY;")
                cur.execute("SET LOCAL statement_timeout = '5s';")
                verified_table = self._validate_live_table(cur, schema_name, table_name)
                cur.execute(
                    f'SELECT * FROM "{schema_name}"."{verified_table}" LIMIT %s;',
                    (safe_limit,),
                )
                columns = [desc[0] for desc in (cur.description or [])]
                rows = [
                    {col: self._json_safe(val) for col, val in zip(columns, r)}
                    for r in cur.fetchall()
                ]
                return {"columns": columns, "rows": rows, "row_count": len(rows)}
        finally:
            if conn:
                conn.rollback()
                conn.close()

    def lookup_fk_options(
        self,
        table_name: str,
        schema_name: str = "public",
        search: str = "",
        limit: int = 25,
    ) -> list[Dict[str, Any]]:
        """Return [{value, label}] options for foreign-key dropdowns on any table."""
        safe_limit = max(1, min(int(limit), 100))
        meta = self.get_mutation_metadata(schema_name)
        t_meta = meta.get("tables", {}).get(table_name.lower())
        if not t_meta:
            raise ValueError(f"Table '{table_name}' not found in schema '{schema_name}'.")

        pk_cols = t_meta.get("primary_keys") or list(t_meta["columns"].keys())[:1]
        if not pk_cols:
            return []
        pk_col = pk_cols[0]

        # Pick descriptive text columns for human-readable labels
        text_cols = [
            col
            for col, info in t_meta["columns"].items()
            if col != pk_col and ("char" in info["data_type"] or info["data_type"] == "text")
        ][:2]
        select_cols = [pk_col] + text_cols
        col_sql = ", ".join(f'"{c}"' for c in select_cols)

        conn = None
        try:
            conn = self.get_connection()
            with conn.cursor() as cur:
                cur.execute("SET TRANSACTION READ ONLY;")
                cur.execute("SET LOCAL statement_timeout = '5s';")
                verified_table = self._validate_live_table(cur, schema_name, table_name)
                if search.strip() and text_cols:
                    like_clauses = " OR ".join(f'CAST("{c}" AS TEXT) ILIKE %s' for c in select_cols)
                    params: tuple[Any, ...] = tuple([f"%{search.strip()}%"] * len(select_cols)) + (safe_limit,)
                    cur.execute(
                        f'SELECT {col_sql} FROM "{schema_name}"."{verified_table}" WHERE {like_clauses} ORDER BY "{pk_col}" LIMIT %s;',
                        params,
                    )
                else:
                    cur.execute(
                        f'SELECT {col_sql} FROM "{schema_name}"."{verified_table}" ORDER BY "{pk_col}" LIMIT %s;',
                        (safe_limit,),
                    )
                options: list[Dict[str, Any]] = []
                for row in cur.fetchall():
                    val = self._json_safe(row[0])
                    extras = [str(row[i]) for i in range(1, len(row)) if row[i] is not None]
                    label = f"{val} — {' '.join(extras)}" if extras else str(val)
                    options.append({"value": val, "label": label})
                return options
        finally:
            if conn:
                conn.rollback()
                conn.close()
