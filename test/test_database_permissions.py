import os
import sys

import psycopg2
import pytest

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from utils.database import (
    get_deleter_connection,
    get_reader_connection,
    get_reconciler_connection,
    get_writer_connection,
)


def _pg_live() -> bool:
    try:
        c = get_reader_connection()
        c.close()
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _pg_live(), reason="Live PostgreSQL unavailable in sandbox or not running")
def test_role_isolation_and_column_privileges_and_receipt_boundary():
    # 1. Reader cannot INSERT, UPDATE, DELETE, DDL, or call receipt functions
    r_conn = get_reader_connection()
    try:
        r_conn.autocommit = True
        with r_conn.cursor() as cur:
            cur.execute("SELECT COUNT(*) FROM public.users;")
            assert cur.fetchone()[0] >= 0

            for forbidden_sql in [
                "INSERT INTO public.users (user_id, first_name, last_name, email, user_type) VALUES (999999, 'a', 'b', 'x@y.z', 'rider');",
                "UPDATE public.users SET city = 'X' WHERE user_id = 1;",
                "DELETE FROM public.users WHERE user_id = 1;",
                "CREATE TABLE public.bad_tbl (id INT);",
                "SELECT governance.check_execution_receipt('00000000-0000-0000-0000-000000000000'::uuid);",
            ]:
                with pytest.raises(psycopg2.Error):
                    cur.execute(forbidden_sql)
    finally:
        r_conn.close()

    # 2. Writer cannot UPDATE PK columns, cannot DELETE, cannot DDL, cannot call setval(), cannot forge receipt MAC
    w_conn = get_writer_connection()
    try:
        w_conn.autocommit = True
        with w_conn.cursor() as cur:
            for forbidden_sql in [
                "UPDATE public.users SET user_id = 999999 WHERE user_id = 1;",
                "UPDATE public.payments SET payment_id = 999999 WHERE payment_id = 1;",
                "DELETE FROM public.payments WHERE payment_id = 1;",
                "DROP TABLE public.payments;",
                "SELECT governance.record_execution_receipt('00000000-0000-0000-0000-000000000000'::uuid, 'a', 'o', 'h', 'UPDATE', 'users', 'COMMITTED', 1, 'forged_mac');",
                "SELECT * FROM governance.execution_receipts;",
            ]:
                with pytest.raises(psycopg2.Error):
                    cur.execute(forbidden_sql)
    finally:
        w_conn.close()

    # 3. Deleter cannot INSERT, UPDATE, DDL, or read governance tables
    d_conn = get_deleter_connection()
    try:
        d_conn.autocommit = True
        with d_conn.cursor() as cur:
            for forbidden_sql in [
                "INSERT INTO public.users (user_id, first_name, last_name, email, user_type) VALUES (999998, 'a', 'b', 'd@y.z', 'rider');",
                "UPDATE public.users SET city = 'X' WHERE user_id = 1;",
                "ALTER TABLE public.users ADD COLUMN pwn TEXT;",
                "SELECT * FROM governance.receipt_secrets;",
            ]:
                with pytest.raises(psycopg2.Error):
                    cur.execute(forbidden_sql)
    finally:
        d_conn.close()

    # 4. Reconciler can ONLY call governance.check_execution_receipt(), zero public table access
    try:
        rec_conn = get_reconciler_connection()
    except RuntimeError:
        pytest.skip("DB_RECONCILE_USER not configured yet in .env")
    try:
        rec_conn.autocommit = True
        with rec_conn.cursor() as cur:
            cur.execute("SELECT * FROM governance.check_execution_receipt('00000000-0000-0000-0000-000000000000'::uuid);")
            with pytest.raises(psycopg2.Error):
                cur.execute("SELECT * FROM public.users LIMIT 1;")
    finally:
        rec_conn.close()
