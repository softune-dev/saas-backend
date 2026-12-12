-- =============================================================================
-- 095_investor_inquiries.sql: messages from the landing /investors page
-- (app/api/investors.py), listed for platform admins only.
--
-- RUN BEFORE the new backend is deployed (safe to run now): it only adds one
-- table the old code never reads. Safe to run twice. Platform-level, so no
-- tenant_id.
-- =============================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS investor_inquiries (
    id           uuid        PRIMARY KEY DEFAULT gen_random_uuid(),
    name         text        NOT NULL,
    email        text        NOT NULL,
    phone        text,
    organization text,
    message      text        NOT NULL,
    status       text        NOT NULL DEFAULT 'new'
                 CONSTRAINT investor_inquiries_status_check
                 CHECK (status IN ('new', 'contacted', 'closed')),
    created_at   timestamptz NOT NULL DEFAULT now(),
    updated_at   timestamptz NOT NULL DEFAULT now()
);

-- Serves the superadmin list: newest first.
CREATE INDEX IF NOT EXISTS ix_investor_inquiries_created
    ON investor_inquiries (created_at DESC);

-- The backend bypasses RLS; enabling it with no policies keeps contact details
-- away from Supabase's public REST roles.
ALTER TABLE investor_inquiries ENABLE ROW LEVEL SECURITY;
COMMIT;

-- Check afterwards (expect 0):
--   SELECT count(*) FROM investor_inquiries;
