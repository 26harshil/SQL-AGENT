-- Optional Idempotent Primary-Key Sequence Migration for SQL-AGENT
--
-- MAINTENANCE / LOCKING NOTICE:
-- `ALTER TABLE ... ALTER COLUMN ... SET DEFAULT nextval(...)` acquires an
-- `ACCESS EXCLUSIVE` lock on each table (metadata-only, zero table rewrite,
-- but blocks concurrent queries/transactions while waiting to acquire).
-- Run during a maintenance window with `lock_timeout` set below.

\set ON_ERROR_STOP on

BEGIN;
SET LOCAL lock_timeout = '5s';

DO $$
DECLARE
    rec RECORD;
    seq_name TEXT;
    next_val BIGINT;
BEGIN
    FOR rec IN
        SELECT * FROM (VALUES
            ('users', 'user_id'),
            ('vehicles', 'vehicle_id'),
            ('rides', 'ride_id'),
            ('payments', 'payment_id'),
            ('ratings', 'rating_id')
        ) AS t(tbl, col)
    LOOP
        seq_name := format('%I_%I_seq', rec.tbl, rec.col);
        EXECUTE format('CREATE SEQUENCE IF NOT EXISTS public.%I', seq_name);
        EXECUTE format('ALTER SEQUENCE public.%I OWNED BY public.%I.%I', seq_name, rec.tbl, rec.col);
        EXECUTE format('SELECT COALESCE(MAX(%I), 0) + 1 FROM public.%I', rec.col, rec.tbl) INTO next_val;
        EXECUTE format('SELECT pg_catalog.setval(%L, %s, false)', 'public.' || seq_name, next_val);
        EXECUTE format(
            'ALTER TABLE public.%I ALTER COLUMN %I SET DEFAULT pg_catalog.nextval(%L)',
            rec.tbl, rec.col, 'public.' || seq_name
        );
        EXECUTE format('GRANT USAGE, SELECT ON SEQUENCE public.%I TO sql_agent_writer', seq_name);
    END LOOP;
END $$;

COMMIT;
