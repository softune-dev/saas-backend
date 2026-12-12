-- =============================================================================
-- 093_platform_status.sql: the maintenance switches (app/maintenance.py).
--
-- RUN BEFORE the new backend is deployed (safe to run now): it only adds one
-- small table the old code never reads. Two rows, both switched OFF. Safe to
-- run twice. Until it has run, the backend treats everything as "no
-- maintenance" instead of failing, so a deploy that comes first is harmless
-- too, but the superadmin page cannot save until the table exists.
--
-- Rows: 'dashboard' (the merchant dashboard shows a maintenance screen instead
-- of loading) and 'ai' (the AI chat bar says it is being worked on, and the AI
-- endpoints answer 503). Stores and checkout are never put in maintenance.
-- =============================================================================

BEGIN;
SET LOCAL lock_timeout = '5s';

CREATE TABLE IF NOT EXISTS platform_status (
    -- The primary key is the lookup; there is no other way this is queried.
    key        text        PRIMARY KEY CONSTRAINT platform_status_key_check CHECK (key IN ('dashboard', 'ai')),
    enabled    boolean     NOT NULL DEFAULT false,
    message_en text        NOT NULL DEFAULT '',
    message_bn text        NOT NULL DEFAULT '',
    -- When the work is expected to finish; shown to people, never enforced.
    back_at    timestamptz,
    updated_at timestamptz NOT NULL DEFAULT now(),
    -- Plain id, no foreign key: the row should outlive a deleted admin.
    updated_by uuid
);

INSERT INTO platform_status (key) VALUES ('dashboard'), ('ai') ON CONFLICT (key) DO NOTHING;

-- Same reasoning as 087/090/092: the backend bypasses RLS; enabling it with no
-- policies only walls off Supabase's public REST roles.
ALTER TABLE platform_status ENABLE ROW LEVEL SECURITY;
COMMIT;

-- Check afterwards (expect 2 rows, both enabled = false):
--   SELECT key, enabled FROM platform_status ORDER BY key;
