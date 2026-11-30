"""
Safe PostgreSQL role, governance schema, and privilege setup runner.

Reads admin credentials, target DATABASE, TABLE_OWNERS, and RECEIPT_HMAC_SECRET
from environment variables and uses psycopg2.sql.Identifier for all SQL identifiers.
"""

from __future__ import annotations

import getpass
import os
import re
import sys
from pathlib import Path

import psycopg2
from dotenv import load_dotenv
from psycopg2 import sql

load_dotenv()

_VALID_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_PLACEHOLDERS = {
    "your_reconciler_password_here",
    "your_admin_password_here",
    "replace_with_32_byte_random_hex_secret",
    "replace_with_different_32_byte_random_hex_secret",
}


def _validate_identifier(value: str, label: str) -> str:
    if not value or not _VALID_IDENT.fullmatch(value):
        raise ValueError(f"Unsafe PostgreSQL identifier for {label}: {value!r}")
    return value


def main() -> None:
    admin_user = os.getenv("PG_ADMIN_USER", "postgres")
    legacy_user = os.getenv("USER", "").strip()
    admin_password = os.getenv("PG_ADMIN_PASSWORD") or (
        os.getenv("PASSWORD") if legacy_user == admin_user else None
    )
    if not admin_password and sys.stdin.isatty():
        admin_password = getpass.getpass(f"PostgreSQL admin password for '{admin_user}': ")
    host = os.getenv("HOST", "localhost")
    port = int(os.getenv("PORT", "5432"))
    db_name = _validate_identifier(os.getenv("DATABASE", "postgres"), "DATABASE")

    owners_raw = os.getenv("TABLE_OWNERS", admin_user)
    table_owners = [_validate_identifier(o.strip(), "TABLE_OWNERS") for o in owners_raw.split(",") if o.strip()]

    receipt_hmac_secret = os.getenv("RECEIPT_HMAC_SECRET", "")
    if not receipt_hmac_secret or receipt_hmac_secret in _PLACEHOLDERS:
        raise RuntimeError("RECEIPT_HMAC_SECRET must be set to a real secret in .env before running setup_db_security.py")

    if not admin_password or admin_password in _PLACEHOLDERS:
        raise RuntimeError("Set PG_ADMIN_PASSWORD in .env (or enter it when prompted) to run role setup.")

    sql_path = Path(__file__).parent / "setup_postgres_roles.sql"
    raw_sql = sql_path.read_text(encoding="utf-8")

    # Strip psql metacommands and replace psql identifier/literal placeholders safely
    lines = [ln for ln in raw_sql.splitlines() if not ln.strip().startswith("\\")]
    cleaned = "\n".join(lines)

    conn = psycopg2.connect(
        host=host,
        port=port,
        dbname=db_name,
        user=admin_user,
        password=admin_password,
        connect_timeout=10,
    )
    conn.autocommit = True
    try:
        with conn.cursor() as cur:
            # Render identifier-safe substitutions for psql placeholders
            db_ident = sql.Identifier(db_name).as_string(conn)
            owner_ident = sql.Identifier(table_owners[0]).as_string(conn)
            secret_lit = sql.Literal(receipt_hmac_secret).as_string(conn)

            rendered = (
                cleaned.replace(':"db_name"', db_ident)
                .replace(':"table_owner"', owner_ident)
                .replace(":'receipt_hmac_secret'", secret_lit)
            )
            cur.execute(rendered)

            # Configure ALTER DEFAULT PRIVILEGES for every additional table owner
            for extra_owner in table_owners[1:]:
                owner_q = sql.Identifier(extra_owner)
                cur.execute(
                    sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public GRANT SELECT ON TABLES TO sql_agent_reader").format(owner_q)
                )
                cur.execute(
                    sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public GRANT SELECT, INSERT ON TABLES TO sql_agent_writer").format(owner_q)
                )
                cur.execute(
                    sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public GRANT SELECT, DELETE ON TABLES TO sql_agent_deleter").format(owner_q)
                )
                cur.execute(
                    sql.SQL("ALTER DEFAULT PRIVILEGES FOR ROLE {} IN SCHEMA public GRANT USAGE, SELECT ON SEQUENCES TO sql_agent_writer").format(owner_q)
                )

            # Optional role passwords from .env if set
            role_pw_map = {
                "sql_agent_reader": os.getenv("DB_READ_PASSWORD") or os.getenv("PASSWORD"),
                "sql_agent_writer": os.getenv("DB_WRITE_PASSWORD"),
                "sql_agent_deleter": os.getenv("DB_DELETE_PASSWORD"),
                "sql_agent_reconciler": os.getenv("DB_RECONCILE_PASSWORD"),
            }
            for r_name, r_pw in role_pw_map.items():
                if r_pw:
                    if r_pw in _PLACEHOLDERS:
                        raise RuntimeError(
                            f"Placeholder password configured for '{r_name}'. Update .env with a real password."
                        )
                    cur.execute(
                        sql.SQL("ALTER ROLE {} WITH PASSWORD {}").format(
                            sql.Identifier(r_name), sql.Literal(r_pw)
                        )
                    )

        print(f"PostgreSQL security roles, governance schema, and fail-closed audits verified on '{db_name}'.")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
