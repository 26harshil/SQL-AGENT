-- PostgreSQL Least-Privilege Security Setup for SQL-AGENT
-- Usage (psql):
--   psql -v ON_ERROR_STOP=1 -v db_name=postgres -v table_owner=postgres -v receipt_hmac_secret='CHANGE_ME' -f scripts/setup_postgres_roles.sql
-- Or run: python scripts/setup_db_security.py

\set ON_ERROR_STOP on

-- 1. Create roles idempotently if missing, and enforce non-privileged attributes
DO $$
DECLARE
    r_name TEXT;
BEGIN
    FOREACH r_name IN ARRAY ARRAY['sql_agent_reader', 'sql_agent_writer', 'sql_agent_deleter', 'sql_agent_reconciler']
    LOOP
        IF NOT EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = r_name) THEN
            EXECUTE format('CREATE ROLE %I LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT', r_name);
        ELSE
            EXECUTE format('ALTER ROLE %I NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION NOBYPASSRLS NOINHERIT', r_name);
        END IF;
    END LOOP;
END $$;

-- 2. Preserve existing eval_reader dependency explicitly before tightening PUBLIC
DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'eval_reader') THEN
        EXECUTE 'GRANT USAGE ON SCHEMA public TO eval_reader';
        EXECUTE 'GRANT SELECT ON public.users, public.vehicles, public.rides, public.payments, public.ratings TO eval_reader';
    END IF;
END $$;

-- 3. Tighten PUBLIC privileges on database, schema, tables, and sequences
REVOKE CREATE ON DATABASE :"db_name" FROM PUBLIC;
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM PUBLIC;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM PUBLIC;

-- 4. Grant minimum CONNECT and schema USAGE
GRANT CONNECT ON DATABASE :"db_name" TO sql_agent_reader, sql_agent_writer, sql_agent_deleter, sql_agent_reconciler;
GRANT USAGE ON SCHEMA public TO sql_agent_reader, sql_agent_writer, sql_agent_deleter;
REVOKE ALL ON SCHEMA public FROM sql_agent_reconciler;

-- 5. Reader role: strictly SELECT on public business tables
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM sql_agent_reader;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM sql_agent_reader;
GRANT SELECT ON public.users, public.vehicles, public.rides, public.payments, public.ratings TO sql_agent_reader;

-- 6. Writer role: SELECT, INSERT, and explicit COLUMN-LEVEL UPDATE (no PKs, no DELETE)
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM sql_agent_writer;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM sql_agent_writer;
GRANT SELECT, INSERT ON public.users, public.vehicles, public.rides, public.payments, public.ratings TO sql_agent_writer;

GRANT UPDATE (first_name, last_name, email, phone, city, province, user_type, signup_date, is_active)
    ON public.users TO sql_agent_writer;
GRANT UPDATE (driver_id, make, model, year, license_plate, color, is_active)
    ON public.vehicles TO sql_agent_writer;
GRANT UPDATE (rider_id, driver_id, requested_at, pickup_time, dropoff_time,
              pickup_latitude, pickup_longitude, dropoff_latitude, dropoff_longitude,
              distance_km, fare, surge_multiplier, status, cancellation_reason)
    ON public.rides TO sql_agent_writer;
GRANT UPDATE (ride_id, user_id, amount, payment_method, payment_status, transaction_id, payment_time)
    ON public.payments TO sql_agent_writer;
GRANT UPDATE (ride_id, rider_id, driver_id, rating, comment, rated_at)
    ON public.ratings TO sql_agent_writer;

GRANT USAGE, SELECT ON ALL SEQUENCES IN SCHEMA public TO sql_agent_writer;

-- 7. Deleter role: SELECT + DELETE only (no INSERT, no UPDATE, no sequence access)
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM sql_agent_deleter;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM sql_agent_deleter;
GRANT SELECT, DELETE ON public.users, public.vehicles, public.rides, public.payments, public.ratings TO sql_agent_deleter;

-- 8. Reconciler role: zero public table/sequence access
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM sql_agent_reconciler;
REVOKE ALL ON ALL SEQUENCES IN SCHEMA public FROM sql_agent_reconciler;

-- 9. Owner-specific default privileges for future tables & sequences
ALTER DEFAULT PRIVILEGES FOR ROLE :"table_owner" IN SCHEMA public
    GRANT SELECT ON TABLES TO sql_agent_reader;
ALTER DEFAULT PRIVILEGES FOR ROLE :"table_owner" IN SCHEMA public
    GRANT SELECT, INSERT ON TABLES TO sql_agent_writer;
ALTER DEFAULT PRIVILEGES FOR ROLE :"table_owner" IN SCHEMA public
    GRANT SELECT, DELETE ON TABLES TO sql_agent_deleter;
ALTER DEFAULT PRIVILEGES FOR ROLE :"table_owner" IN SCHEMA public
    GRANT USAGE, SELECT ON SEQUENCES TO sql_agent_writer;

-- 10. Isolated governance schema + HMAC-authenticated execution receipts
CREATE EXTENSION IF NOT EXISTS pgcrypto WITH SCHEMA public;

CREATE SCHEMA IF NOT EXISTS governance;
REVOKE ALL ON SCHEMA governance FROM PUBLIC;
REVOKE ALL ON SCHEMA governance FROM sql_agent_reader;
GRANT USAGE ON SCHEMA governance TO sql_agent_writer, sql_agent_deleter, sql_agent_reconciler;

CREATE TABLE IF NOT EXISTS governance.execution_receipts (
    idempotency_key   UUID PRIMARY KEY,
    approval_id       TEXT NOT NULL UNIQUE,
    operation_id      TEXT NOT NULL,
    plan_hash         TEXT NOT NULL,
    operation_type    TEXT NOT NULL
        CHECK (operation_type IN ('INSERT', 'UPDATE', 'DELETE')),
    target_table      TEXT NOT NULL,
    execution_outcome TEXT NOT NULL DEFAULT 'COMMITTED'
        CHECK (execution_outcome = 'COMMITTED'),
    affected_rows     INTEGER NOT NULL
        CHECK (affected_rows >= 0),
    pg_txid           BIGINT NOT NULL,
    receipt_mac       TEXT NOT NULL,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT pg_catalog.clock_timestamp(),
    CONSTRAINT valid_plan_hash
        CHECK (plan_hash ~ '^[0-9a-f]{64}$'),
    CONSTRAINT valid_receipt_mac
        CHECK (receipt_mac ~ '^[0-9a-f]{64}$')
);

CREATE TABLE IF NOT EXISTS governance.receipt_secrets (
    key_id      TEXT PRIMARY KEY,
    hmac_secret TEXT NOT NULL,
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT pg_catalog.now()
);

REVOKE ALL ON governance.execution_receipts FROM PUBLIC, sql_agent_reader, sql_agent_writer, sql_agent_deleter, sql_agent_reconciler;
REVOKE ALL ON governance.receipt_secrets FROM PUBLIC, sql_agent_reader, sql_agent_writer, sql_agent_deleter, sql_agent_reconciler;

INSERT INTO governance.receipt_secrets (key_id, hmac_secret)
VALUES ('active', :'receipt_hmac_secret')
ON CONFLICT (key_id) DO UPDATE SET hmac_secret = EXCLUDED.hmac_secret, updated_at = pg_catalog.now();

CREATE OR REPLACE FUNCTION governance.record_execution_receipt(
    p_idempotency_key   UUID,
    p_approval_id       TEXT,
    p_operation_id      TEXT,
    p_plan_hash         TEXT,
    p_operation_type    TEXT,
    p_target_table      TEXT,
    p_execution_outcome TEXT,
    p_affected_rows     INTEGER,
    p_receipt_mac       TEXT
) RETURNS VOID
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog, governance, pg_temp
AS $$
DECLARE
    v_secret   TEXT;
    v_payload  TEXT;
    v_expected TEXT;
BEGIN
    -- Restrict callers to the appropriate database service role.
    IF p_operation_type IN ('INSERT', 'UPDATE') THEN
        IF session_user <> 'sql_agent_writer' THEN
            RAISE EXCEPTION 'Unauthorized receipt writer role';
        END IF;
    ELSIF p_operation_type = 'DELETE' THEN
        IF session_user <> 'sql_agent_deleter' THEN
            RAISE EXCEPTION 'Unauthorized receipt deleter role';
        END IF;
    ELSE
        RAISE EXCEPTION 'Unsupported operation type';
    END IF;

    -- Restrict receipts to approved application tables.
    IF p_target_table NOT IN ('users', 'vehicles', 'rides', 'payments', 'ratings') THEN
        RAISE EXCEPTION 'Unsupported target table: %', p_target_table;
    END IF;

    IF p_execution_outcome <> 'COMMITTED' THEN
        RAISE EXCEPTION 'Invalid execution outcome';
    END IF;

    IF p_affected_rows IS NULL OR p_affected_rows < 0 THEN
        RAISE EXCEPTION 'Invalid affected row count';
    END IF;

    IF p_plan_hash !~ '^[0-9a-f]{64}$'
       OR p_receipt_mac !~ '^[0-9a-f]{64}$' THEN
        RAISE EXCEPTION 'Invalid plan hash or receipt MAC';
    END IF;

    SELECT s.hmac_secret INTO v_secret
    FROM governance.receipt_secrets s
    WHERE s.key_id = 'active';

    IF v_secret IS NULL OR v_secret = '' THEN
        RAISE EXCEPTION 'Receipt HMAC secret is not configured';
    END IF;

    v_payload := p_idempotency_key::text || '|' || p_approval_id || '|' ||
                 p_operation_id || '|' || p_plan_hash || '|' ||
                 p_operation_type || '|' || p_target_table || '|' ||
                 p_execution_outcome || '|' || p_affected_rows::text;

    v_expected := pg_catalog.encode(
        public.hmac(
            pg_catalog.convert_to(v_payload, 'UTF8'),
            pg_catalog.convert_to(v_secret, 'UTF8'),
            'sha256'
        ),
        'hex'
    );

    IF p_receipt_mac IS DISTINCT FROM v_expected THEN
        RAISE EXCEPTION 'Invalid execution receipt MAC';
    END IF;

    INSERT INTO governance.execution_receipts (
        idempotency_key, approval_id, operation_id, plan_hash,
        operation_type, target_table, execution_outcome, affected_rows, pg_txid, receipt_mac
    ) VALUES (
        p_idempotency_key, p_approval_id, p_operation_id, p_plan_hash,
        p_operation_type, p_target_table, p_execution_outcome, p_affected_rows,
        pg_catalog.pg_current_xact_id()::text::bigint, p_receipt_mac
    );
END;
$$;

DROP FUNCTION IF EXISTS governance.check_execution_receipt(UUID);

CREATE OR REPLACE FUNCTION governance.check_execution_receipt(
    p_idempotency_key UUID
) RETURNS TABLE (
    idempotency_key   UUID,
    approval_id       TEXT,
    operation_id      TEXT,
    plan_hash         TEXT,
    operation_type    TEXT,
    target_table      TEXT,
    execution_outcome TEXT,
    affected_rows     INTEGER,
    pg_txid           BIGINT,
    receipt_mac       TEXT,
    created_at        TIMESTAMPTZ
)
LANGUAGE sql
STABLE
SECURITY DEFINER
SET search_path = pg_catalog, governance, pg_temp
AS $$
    SELECT r.idempotency_key, r.approval_id, r.operation_id, r.plan_hash,
           r.operation_type, r.target_table, r.execution_outcome, r.affected_rows,
           r.pg_txid, r.receipt_mac, r.created_at
    FROM governance.execution_receipts AS r
    WHERE r.idempotency_key = p_idempotency_key;
$$;

REVOKE ALL ON FUNCTION governance.record_execution_receipt(UUID, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, INTEGER, TEXT) FROM PUBLIC;
REVOKE ALL ON FUNCTION governance.check_execution_receipt(UUID) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION governance.record_execution_receipt(UUID, TEXT, TEXT, TEXT, TEXT, TEXT, TEXT, INTEGER, TEXT)
    TO sql_agent_writer, sql_agent_deleter;
GRANT EXECUTE ON FUNCTION governance.check_execution_receipt(UUID)
    TO sql_agent_reconciler;

-- 11. Fail-closed verification of attributes, memberships, ACLs (incl. null ACLs), sequences, functions, and columns
DO $$
DECLARE
    bad_count INT;
    r_name TEXT;
    t_name TEXT;
    col_rec RECORD;
    seq_rec RECORD;
    fn_rec RECORD;
    allowed_writer_cols TEXT[];
BEGIN
    -- A. Role attributes
    SELECT COUNT(*) INTO bad_count
    FROM pg_catalog.pg_roles
    WHERE rolname IN ('sql_agent_reader', 'sql_agent_writer', 'sql_agent_deleter', 'sql_agent_reconciler')
      AND (rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls OR rolinherit);
    IF bad_count > 0 THEN
        RAISE EXCEPTION 'Security audit failed: agent role has prohibited role attributes';
    END IF;

    -- B. Recursive role memberships / SET ROLE paths
    WITH RECURSIVE members AS (
        SELECT roleid, member FROM pg_catalog.pg_auth_members
        UNION
        SELECT m.roleid, am.member FROM members m
        JOIN pg_catalog.pg_auth_members am ON am.roleid = m.member
    )
    SELECT COUNT(*) INTO bad_count
    FROM members mb
    JOIN pg_catalog.pg_roles r1 ON r1.oid = mb.roleid
    JOIN pg_catalog.pg_roles r2 ON r2.oid = mb.member
    WHERE r1.rolname IN ('sql_agent_reader', 'sql_agent_writer', 'sql_agent_deleter', 'sql_agent_reconciler')
       OR r2.rolname IN ('sql_agent_reader', 'sql_agent_writer', 'sql_agent_deleter', 'sql_agent_reconciler');
    IF bad_count > 0 THEN
        RAISE EXCEPTION 'Security audit failed: unexpected role membership / SET ROLE path';
    END IF;

    -- C. Direct PUBLIC ACL inspection (handling NULL ACLs with acldefault)
    SELECT COUNT(*) INTO bad_count
    FROM pg_catalog.pg_namespace ns,
         LATERAL pg_catalog.aclexplode(COALESCE(ns.nspacl, pg_catalog.acldefault('n', ns.nspowner))) acl
    WHERE ns.nspname IN ('public', 'governance')
      AND acl.grantee = 0
      AND (acl.privilege_type = 'CREATE' OR (ns.nspname = 'governance' AND acl.privilege_type = 'USAGE'));
    IF bad_count > 0 THEN
        RAISE EXCEPTION 'Security audit failed: PUBLIC has CREATE on schema or USAGE on governance';
    END IF;

    SELECT COUNT(*) INTO bad_count
    FROM pg_catalog.pg_database db,
         LATERAL pg_catalog.aclexplode(COALESCE(db.datacl, pg_catalog.acldefault('d', db.datdba))) acl
    WHERE db.datname = pg_catalog.current_database()
      AND acl.grantee = 0
      AND acl.privilege_type = 'CREATE';
    IF bad_count > 0 THEN
        RAISE EXCEPTION 'Security audit failed: PUBLIC has CREATE on database';
    END IF;

    SELECT COUNT(*) INTO bad_count
    FROM pg_catalog.pg_class c
    JOIN pg_catalog.pg_namespace ns ON ns.oid = c.relnamespace,
         LATERAL pg_catalog.aclexplode(COALESCE(c.relacl, pg_catalog.acldefault(CASE WHEN c.relkind = 'S' THEN 's' ELSE 'r' END, c.relowner))) acl
    WHERE ns.nspname IN ('public', 'governance')
      AND c.relkind IN ('r', 'p', 'S')
      AND acl.grantee = 0;
    IF bad_count > 0 THEN
        RAISE EXCEPTION 'Security audit failed: PUBLIC retains privileges on tables or sequences';
    END IF;

    SELECT COUNT(*) INTO bad_count
    FROM pg_catalog.pg_proc p
    JOIN pg_catalog.pg_namespace ns ON ns.oid = p.pronamespace,
         LATERAL pg_catalog.aclexplode(COALESCE(p.proacl, pg_catalog.acldefault('f', p.proowner))) acl
    WHERE (ns.nspname = 'governance' OR (ns.nspname = 'public' AND p.prosecdef))
      AND acl.grantee = 0
      AND acl.privilege_type = 'EXECUTE';
    IF bad_count > 0 THEN
        RAISE EXCEPTION 'Security audit failed: PUBLIC has EXECUTE on governance or SECURITY DEFINER functions';
    END IF;

    -- D. Database / schema CREATE + unnecessary table privileges + exhaustive per-column effective privileges
    FOREACH r_name IN ARRAY ARRAY['sql_agent_reader', 'sql_agent_writer', 'sql_agent_deleter', 'sql_agent_reconciler']
    LOOP
        IF pg_catalog.has_database_privilege(r_name, pg_catalog.current_database(), 'CREATE')
           OR pg_catalog.has_schema_privilege(r_name, 'public', 'CREATE')
           OR pg_catalog.has_schema_privilege(r_name, 'governance', 'CREATE') THEN
            RAISE EXCEPTION 'Security audit failed: role % has CREATE privilege', r_name;
        END IF;
    END LOOP;

    FOR t_name IN SELECT unnest(ARRAY['users', 'vehicles', 'rides', 'payments', 'ratings'])
    LOOP
        -- Unnecessary TRIGGER / REFERENCES / TRUNCATE
        FOREACH r_name IN ARRAY ARRAY['sql_agent_reader', 'sql_agent_writer', 'sql_agent_deleter', 'sql_agent_reconciler']
        LOOP
            IF pg_catalog.has_table_privilege(r_name, 'public.' || t_name, 'TRIGGER')
               OR pg_catalog.has_table_privilege(r_name, 'public.' || t_name, 'REFERENCES')
               OR pg_catalog.has_table_privilege(r_name, 'public.' || t_name, 'TRUNCATE') THEN
                RAISE EXCEPTION 'Security audit failed: role % has TRIGGER/REFERENCES/TRUNCATE on %', r_name, t_name;
            END IF;
        END LOOP;

        IF t_name = 'users' THEN
            allowed_writer_cols := ARRAY['first_name','last_name','email','phone','city','province','user_type','signup_date','is_active'];
        ELSIF t_name = 'vehicles' THEN
            allowed_writer_cols := ARRAY['driver_id','make','model','year','license_plate','color','is_active'];
        ELSIF t_name = 'rides' THEN
            allowed_writer_cols := ARRAY['rider_id','driver_id','requested_at','pickup_time','dropoff_time','pickup_latitude','pickup_longitude','dropoff_latitude','dropoff_longitude','distance_km','fare','surge_multiplier','status','cancellation_reason'];
        ELSIF t_name = 'payments' THEN
            allowed_writer_cols := ARRAY['ride_id','user_id','amount','payment_method','payment_status','transaction_id','payment_time'];
        ELSE
            allowed_writer_cols := ARRAY['ride_id','rider_id','driver_id','rating','comment','rated_at'];
        END IF;

        FOR col_rec IN
            SELECT a.attname
            FROM pg_catalog.pg_attribute a
            JOIN pg_catalog.pg_class c ON c.oid = a.attrelid
            JOIN pg_catalog.pg_namespace ns ON ns.oid = c.relnamespace
            WHERE ns.nspname = 'public' AND c.relname = t_name
              AND a.attnum > 0 AND NOT a.attisdropped
        LOOP
            IF pg_catalog.has_column_privilege('sql_agent_reader', 'public.' || t_name, col_rec.attname, 'INSERT')
               OR pg_catalog.has_column_privilege('sql_agent_reader', 'public.' || t_name, col_rec.attname, 'UPDATE') THEN
                RAISE EXCEPTION 'Reader has write privilege on %.%', t_name, col_rec.attname;
            END IF;

            IF pg_catalog.has_column_privilege('sql_agent_deleter', 'public.' || t_name, col_rec.attname, 'INSERT')
               OR pg_catalog.has_column_privilege('sql_agent_deleter', 'public.' || t_name, col_rec.attname, 'UPDATE') THEN
                RAISE EXCEPTION 'Deleter has INSERT/UPDATE privilege on %.%', t_name, col_rec.attname;
            END IF;

            IF pg_catalog.has_column_privilege('sql_agent_reconciler', 'public.' || t_name, col_rec.attname, 'SELECT')
               OR pg_catalog.has_column_privilege('sql_agent_reconciler', 'public.' || t_name, col_rec.attname, 'INSERT')
               OR pg_catalog.has_column_privilege('sql_agent_reconciler', 'public.' || t_name, col_rec.attname, 'UPDATE') THEN
                RAISE EXCEPTION 'Reconciler has table privilege on %.%', t_name, col_rec.attname;
            END IF;

            IF col_rec.attname = ANY(allowed_writer_cols) THEN
                IF NOT pg_catalog.has_column_privilege('sql_agent_writer', 'public.' || t_name, col_rec.attname, 'UPDATE') THEN
                    RAISE EXCEPTION 'Writer missing expected UPDATE on %.%', t_name, col_rec.attname;
                END IF;
            ELSE
                IF pg_catalog.has_column_privilege('sql_agent_writer', 'public.' || t_name, col_rec.attname, 'UPDATE') THEN
                    RAISE EXCEPTION 'Writer has forbidden UPDATE on %.%', t_name, col_rec.attname;
                END IF;
            END IF;
        END LOOP;
    END LOOP;

    -- E. Sequence privilege checks
    FOR seq_rec IN
        SELECT c.relname
        FROM pg_catalog.pg_class c
        JOIN pg_catalog.pg_namespace ns ON ns.oid = c.relnamespace
        WHERE ns.nspname = 'public' AND c.relkind = 'S'
    LOOP
        IF pg_catalog.has_sequence_privilege('sql_agent_writer', 'public.' || seq_rec.relname, 'UPDATE') THEN
            RAISE EXCEPTION 'Writer has forbidden sequence UPDATE (setval) on %', seq_rec.relname;
        END IF;
        FOREACH r_name IN ARRAY ARRAY['sql_agent_reader', 'sql_agent_deleter', 'sql_agent_reconciler']
        LOOP
            IF pg_catalog.has_sequence_privilege(r_name, 'public.' || seq_rec.relname, 'USAGE')
               OR pg_catalog.has_sequence_privilege(r_name, 'public.' || seq_rec.relname, 'SELECT')
               OR pg_catalog.has_sequence_privilege(r_name, 'public.' || seq_rec.relname, 'UPDATE') THEN
                RAISE EXCEPTION 'Role % has unexpected sequence privilege on %', r_name, seq_rec.relname;
            END IF;
        END LOOP;
    END LOOP;

    -- F. Function EXECUTE, SECURITY DEFINER, and governance table checks
    IF pg_catalog.has_function_privilege('sql_agent_reader', 'governance.check_execution_receipt(uuid)', 'EXECUTE')
       OR pg_catalog.has_function_privilege('sql_agent_writer', 'governance.check_execution_receipt(uuid)', 'EXECUTE')
       OR pg_catalog.has_function_privilege('sql_agent_deleter', 'governance.check_execution_receipt(uuid)', 'EXECUTE') THEN
        RAISE EXCEPTION 'Non-reconciler role has EXECUTE on check_execution_receipt';
    END IF;
    IF NOT pg_catalog.has_function_privilege('sql_agent_reconciler', 'governance.check_execution_receipt(uuid)', 'EXECUTE') THEN
        RAISE EXCEPTION 'Reconciler missing EXECUTE on check_execution_receipt';
    END IF;
    IF pg_catalog.has_function_privilege('sql_agent_reader', 'governance.record_execution_receipt(uuid,text,text,text,text,text,text,integer,text)', 'EXECUTE')
       OR pg_catalog.has_function_privilege('sql_agent_reconciler', 'governance.record_execution_receipt(uuid,text,text,text,text,text,text,integer,text)', 'EXECUTE') THEN
        RAISE EXCEPTION 'Reader or reconciler has EXECUTE on record_execution_receipt';
    END IF;
    IF NOT pg_catalog.has_function_privilege('sql_agent_writer', 'governance.record_execution_receipt(uuid,text,text,text,text,text,text,integer,text)', 'EXECUTE')
       OR NOT pg_catalog.has_function_privilege('sql_agent_deleter', 'governance.record_execution_receipt(uuid,text,text,text,text,text,text,integer,text)', 'EXECUTE') THEN
        RAISE EXCEPTION 'Writer or deleter missing EXECUTE on record_execution_receipt';
    END IF;

    SELECT COUNT(*) INTO bad_count
    FROM pg_catalog.pg_proc p
    JOIN pg_catalog.pg_namespace ns ON ns.oid = p.pronamespace
    WHERE ns.nspname = 'governance'
      AND p.proname IN ('record_execution_receipt', 'check_execution_receipt')
      AND p.prosecdef;
    IF bad_count <> 2 THEN
        RAISE EXCEPTION 'Security audit failed: expected 2 SECURITY DEFINER governance functions, found %', bad_count;
    END IF;

    FOREACH r_name IN ARRAY ARRAY['sql_agent_reader', 'sql_agent_writer', 'sql_agent_deleter', 'sql_agent_reconciler']
    LOOP
        IF pg_catalog.has_table_privilege(r_name, 'governance.execution_receipts', 'SELECT, INSERT, UPDATE, DELETE')
           OR pg_catalog.has_table_privilege(r_name, 'governance.receipt_secrets', 'SELECT, INSERT, UPDATE, DELETE') THEN
            RAISE EXCEPTION 'Security audit failed: role % has direct privilege on governance tables', r_name;
        END IF;
    END LOOP;

    -- G. Verify eval_reader preserved if present
    IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = 'eval_reader') THEN
        IF NOT pg_catalog.has_table_privilege('eval_reader', 'public.users', 'SELECT') THEN
            RAISE EXCEPTION 'eval_reader lost SELECT privilege';
        END IF;
    END IF;
END $$;
