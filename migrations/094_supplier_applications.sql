-- =============================================================================
-- 094_supplier_applications.sql: applications from the landing /suppliers page
-- (app/api/suppliers.py), listed for platform admins only.
--
-- RUN BEFORE the new backend is deployed (safe to run now): it only adds one
-- table the old code never reads. Safe to run twice.
--
-- Platform-level, so no tenant_id: the applicant is not a customer of any store
-- and need not have an account.
-- =============================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS supplier_applications (
    id            uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    business_name text        NOT NULL,
    contact_name  text        NOT NULL,
    phone         text        NOT NULL,
    email         text,
    district      text        NOT NULL,
    category      text        NOT NULL,
    message       text        NOT NULL DEFAULT '',
    status        text        NOT NULL DEFAULT 'new'
                  CONSTRAINT supplier_applications_status_check
                  CHECK (status IN ('new', 'contacted', 'approved', 'rejected')),
    created_at    timestamptz NOT NULL DEFAULT now(),
    updated_at    timestamptz NOT NULL DEFAULT now()
);

-- Serves the superadmin list: newest first, optionally one status.
CREATE INDEX IF NOT EXISTS ix_supplier_applications_status_created
    ON supplier_applications (status, created_at DESC);

-- The backend bypasses RLS; enabling it with no policies keeps applicants'
-- phone numbers away from Supabase's public REST roles.
ALTER TABLE supplier_applications ENABLE ROW LEVEL SECURITY;
COMMIT;

-- Check afterwards (expect 0):
--   SELECT count(*) FROM supplier_applications;
