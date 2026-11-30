import os
import sys

import pytest

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from utils.sql_guard import SQLGuard


MOCK_METADATA = {
    "tables": {
        "users": {
            "columns": {
                "user_id": {},
                "first_name": {},
                "last_name": {},
                "email": {},
                "city": {},
                "user_type": {},
                "computed_tag": {},
            },
            "primary_keys": ["user_id"],
            "generated_columns": ["computed_tag"],
        },
        "rides": {
            "columns": {
                "ride_id": {},
                "rider_id": {},
                "driver_id": {},
                "fare": {},
                "status": {},
            },
            "primary_keys": ["ride_id"],
            "generated_columns": [],
        },
        "payments": {
            "columns": {
                "payment_id": {},
                "ride_id": {},
                "user_id": {},
                "amount": {},
                "payment_status": {},
            },
            "primary_keys": ["payment_id"],
            "generated_columns": [],
        },
        "ratings": {
            "columns": {
                "rating_id": {},
                "ride_id": {},
                "rating": {},
            },
            "primary_keys": ["rating_id"],
            "generated_columns": [],
        },
    },
    "pg_proc_builtins": {
        "lower": {"pronamespace": "pg_catalog", "provolatile": "i", "prosecdef": False},
        "round": {"pronamespace": "pg_catalog", "provolatile": "i", "prosecdef": False},
        "coalesce": {"pronamespace": "pg_catalog", "provolatile": "i", "prosecdef": False},
    },
}


def test_valid_mutations():
    guard = SQLGuard()

    # 1. Parameterized INSERT VALUES
    res = guard.validate(
        "INSERT INTO users (user_id, first_name, last_name, email, user_type) "
        "VALUES (%(id)s, %(fn)s, %(ln)s, %(email)s, %(ut)s) RETURNING user_id;",
        expected_operation="INSERT",
        schema_metadata=MOCK_METADATA,
        parameters={"id": 99999, "fn": "Rahul", "ln": "Sharma", "email": "rahul@example.com", "ut": "rider"},
    )
    assert res.is_safe, res.reason

    # 2. Multi-row INSERT VALUES
    res = guard.validate(
        "INSERT INTO users (user_id, first_name, last_name, email, user_type) "
        "VALUES (%(id1)s, %(fn1)s, %(ln1)s, %(e1)s, %(ut1)s), "
        "(%(id2)s, %(fn2)s, %(ln2)s, %(e2)s, %(ut2)s) RETURNING user_id;",
        expected_operation="INSERT",
        schema_metadata=MOCK_METADATA,
        parameters={
            "id1": 1, "fn1": "A", "ln1": "B", "e1": "a@x.com", "ut1": "rider",
            "id2": 2, "fn2": "C", "ln2": "D", "e2": "b@x.com", "ut2": "rider",
        },
    )
    assert res.is_safe, res.reason

    # 3. INSERT ... SELECT with JOIN
    res = guard.validate(
        "INSERT INTO payments (ride_id, user_id, amount, payment_status) "
        "SELECT r.ride_id, r.rider_id, r.fare, %(status)s "
        "FROM rides AS r JOIN users AS u ON u.user_id = r.rider_id "
        "WHERE r.status = %(ride_status)s RETURNING payment_id;",
        expected_operation="INSERT",
        schema_metadata=MOCK_METADATA,
        parameters={"status": "pending", "ride_status": "completed"},
    )
    assert res.is_safe and res.uses_join, res.reason

    # 4. UPDATE with WHERE
    res = guard.validate(
        "UPDATE users SET city = %(city)s WHERE user_id = %(uid)s RETURNING user_id, city;",
        expected_operation="UPDATE",
        schema_metadata=MOCK_METADATA,
        parameters={"city": "Rajkot", "uid": 1},
    )
    assert res.is_safe, res.reason

    # 5. UPDATE ... FROM JOIN
    res = guard.validate(
        "UPDATE payments AS p SET payment_status = %(status)s "
        "FROM rides AS r WHERE p.ride_id = r.ride_id AND r.status = %(ride_status)s "
        "RETURNING p.payment_id, p.payment_status;",
        expected_operation="UPDATE",
        schema_metadata=MOCK_METADATA,
        parameters={"status": "completed", "ride_status": "completed"},
    )
    assert res.is_safe and res.uses_join, res.reason

    # 6. DELETE with WHERE
    res = guard.validate(
        "DELETE FROM payments WHERE payment_id = %(pid)s RETURNING payment_id;",
        expected_operation="DELETE",
        schema_metadata=MOCK_METADATA,
        parameters={"pid": 1},
    )
    assert res.is_safe, res.reason

    # 7. DELETE ... USING JOIN
    res = guard.validate(
        "DELETE FROM payments AS p USING rides AS r "
        "WHERE p.ride_id = r.ride_id AND r.status = %(ride_status)s RETURNING p.payment_id;",
        expected_operation="DELETE",
        schema_metadata=MOCK_METADATA,
        parameters={"ride_status": "cancelled"},
    )
    assert res.is_safe and res.uses_join, res.reason

    # 8. Case-insensitive LOWER(...) and CAST(...) in WHERE predicates
    for sql, params in [
        ("DELETE FROM users WHERE LOWER(first_name) = LOWER(%(w_0)s) RETURNING user_id;", {"w_0": "harshil"}),
        ("DELETE FROM users WHERE LOWER(email) = LOWER(%(w_0)s) RETURNING user_id;", {"w_0": "a@b.com"}),
        ("DELETE FROM users WHERE user_id = CAST(%(w_0)s AS INTEGER) RETURNING user_id;", {"w_0": "10"}),
    ]:
        res = guard.validate(sql, expected_operation="DELETE", schema_metadata=MOCK_METADATA, parameters=params)
        assert res.is_safe, f"{sql} failed: {res.reason}"


@pytest.mark.parametrize(
    "sql,op,params",
    [
        # Missing WHERE
        ("UPDATE users SET city = %(c)s RETURNING user_id;", "UPDATE", {"c": "Rajkot"}),
        ("DELETE FROM payments RETURNING payment_id;", "DELETE", {}),
        # Constant-only / tautological / OR predicates
        ("UPDATE users SET city = %(c)s WHERE TRUE RETURNING user_id;", "UPDATE", {"c": "Rajkot"}),
        ("DELETE FROM users WHERE 1 = 1 RETURNING user_id;", "DELETE", {}),
        ("DELETE FROM users WHERE user_id = user_id RETURNING user_id;", "DELETE", {}),
        ("DELETE FROM users WHERE LOWER(first_name) = LOWER(first_name) RETURNING user_id;", "DELETE", {}),
        ("DELETE FROM users WHERE user_id > %(a)s OR user_id <= %(b)s RETURNING user_id;", "DELETE", {"a": 0, "b": 0}),
        # Join key only without value filter
        ("UPDATE payments AS p SET payment_status = %(s)s FROM rides AS r WHERE p.ride_id = r.ride_id RETURNING p.payment_id;", "UPDATE", {"s": "x"}),
        # DDL & multi-statements
        ("DROP TABLE users;", "DELETE", {}),
        ("TRUNCATE TABLE payments;", "DELETE", {}),
        ("ALTER TABLE users ADD COLUMN x TEXT;", "UPDATE", {}),
        ("UPDATE users SET city = %(c)s WHERE user_id = %(id)s RETURNING user_id; DELETE FROM users;", "UPDATE", {"c": "a", "id": 1}),
        # Unauthorized table / schema / governance access
        ("DELETE FROM secret_table WHERE id = %(id)s RETURNING id;", "DELETE", {"id": 1}),
        ("DELETE FROM governance.execution_receipts WHERE affected_rows = %(n)s RETURNING approval_id;", "DELETE", {"n": 1}),
        # PK and generated column immutability
        ("UPDATE users SET user_id = %(new_id)s WHERE user_id = %(old_id)s RETURNING user_id;", "UPDATE", {"new_id": 2, "old_id": 1}),
        ("UPDATE users SET computed_tag = %(tag)s WHERE user_id = %(id)s RETURNING user_id;", "UPDATE", {"tag": "x", "id": 1}),
        # ON CONFLICT rejected
        ("INSERT INTO users (user_id, first_name) VALUES (%(id)s, %(fn)s) ON CONFLICT (user_id) DO NOTHING RETURNING user_id;", "INSERT", {"id": 1, "fn": "x"}),
        # Outer join rejected
        ("UPDATE payments AS p SET payment_status = %(s)s FROM rides AS r LEFT JOIN users AS u ON u.user_id = r.rider_id WHERE p.ride_id = r.ride_id AND r.status = %(rs)s RETURNING p.payment_id;", "UPDATE", {"s": "a", "rs": "b"}),
        # Volatile / UDF / receipt functions rejected
        ("INSERT INTO payments (ride_id, user_id, amount) SELECT r.ride_id, r.rider_id, random() FROM rides AS r WHERE r.status = %(rs)s RETURNING payment_id;", "INSERT", {"rs": "completed"}),
        ("INSERT INTO payments (ride_id, user_id, amount) SELECT r.ride_id, r.rider_id, my_custom_udf(r.fare) FROM rides AS r WHERE r.status = %(rs)s RETURNING payment_id;", "INSERT", {"rs": "completed"}),
        ("DELETE FROM payments WHERE payment_id = %(id)s AND pg_sleep(1) IS NULL RETURNING payment_id;", "DELETE", {"id": 1}),
        # Missing RETURNING
        ("DELETE FROM payments WHERE payment_id = %(id)s;", "DELETE", {"id": 1}),
        # Unparameterized literals & positional %s
        ("DELETE FROM payments WHERE payment_id = 10 RETURNING payment_id;", "DELETE", {}),
        ("DELETE FROM payments WHERE payment_id = %s RETURNING payment_id;", "DELETE", {}),
        # Nested DML inside subquery
        ("UPDATE users SET city = (DELETE FROM payments WHERE payment_id = %(p)s RETURNING payment_status) WHERE user_id = %(id)s RETURNING user_id;", "UPDATE", {"p": 1, "id": 1}),
    ],
)
def test_invalid_mutations_rejected(sql, op, params):
    guard = SQLGuard()
    res = guard.validate(sql, expected_operation=op, schema_metadata=MOCK_METADATA, parameters=params)
    assert not res.is_safe, f"Expected rejection for SQL: {sql}"


def test_insert_values_exceeding_max_affected_rows_rejected(monkeypatch):
    monkeypatch.setenv("MAX_AFFECTED_ROWS", "2")
    guard = SQLGuard()
    sql = (
        "INSERT INTO users (user_id, first_name) VALUES "
        "(%(a)s, %(b)s), (%(c)s, %(d)s), (%(e)s, %(f)s) RETURNING user_id;"
    )
    res = guard.validate(
        sql,
        expected_operation="INSERT",
        schema_metadata=MOCK_METADATA,
        parameters={"a": 1, "b": "x", "c": 2, "d": "y", "e": 3, "f": "z"},
    )
    assert not res.is_safe and "MAX_AFFECTED_ROWS" in res.reason
