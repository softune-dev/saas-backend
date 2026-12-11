-- =============================================================================
-- 092_unactivated.sql: which warnings a never-activated Free account has been
-- sent (app/unactivated.py).
--
-- RUN BEFORE the new backend is deployed (safe to run now): it only adds one
-- table the old code never reads. Nothing is changed or deleted. Safe to run
-- twice. A separate table from tenant_inactivity on purpose: the two rules
-- count warnings against different clocks and must never overwrite each other.
--
-- A row exists only once a warning email has really been sent. The job deletes
-- an account only when its row shows the final warning for the activity time the
-- account still has.
-- =============================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS tenant_unactivated (
    -- The primary key also serves the foreign key: the job reads rows by
    -- tenant, and deleting a tenant finds its row through it.
    tenant_id  uuid        PRIMARY KEY REFERENCES tenants(id) ON DELETE CASCADE,
    stage      smallint    NOT NULL CONSTRAINT tenant_unactivated_stage_check CHECK (stage BETWEEN 1 AND 2),
    -- When the latest warning was sent.
    warned_at  timestamptz NOT NULL,
    -- tenants.last_active_at as it was when the warnings were counted. Any new
    -- activity moves that column, which voids them.
    warned_for timestamptz NOT NULL
);

-- Same reasoning as 087/090: the backend connects as postgres and bypasses RLS;
-- enabling it with no policies only walls off Supabase's public REST roles.
ALTER TABLE tenant_unactivated ENABLE ROW LEVEL SECURITY;
COMMIT;

-- deleted_accounts.reason (090) is free text, so 'unactivated' needs no change.
-- Check afterwards (expect 1 row):
--   SELECT tablename FROM pg_tables WHERE tablename = 'tenant_unactivated';
