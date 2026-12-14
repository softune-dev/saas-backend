-- One free month, then pay or the store is locked and later deleted
-- (docs/superpowers/specs/2026-12-15-free-month-design.md).
--
-- RUN THIS ON LAUNCH DAY, just before deploying: it starts the 30 days for
-- every existing Free store.

-- When the free month ends. NULL means no deadline, so anything unexpected is
-- kept. Only read while plan = 'free'.
ALTER TABLE tenants ADD COLUMN IF NOT EXISTS free_ends_at timestamptz;

-- Existing Free stores get a fresh month. Staff workspaces get no deadline.
UPDATE tenants t
   SET free_ends_at = now() + interval '30 days'
 WHERE t.plan = 'free'
   AND t.free_ends_at IS NULL
   AND NOT EXISTS (SELECT 1 FROM users u WHERE u.tenant_id = t.id AND u.is_superadmin);

-- The deletion job's query: Free stores whose date has passed or is close.
CREATE INDEX IF NOT EXISTS ix_tenants_free_ends_at ON tenants (free_ends_at) WHERE plan = 'free';

-- The warning emails sent to one store. `warned_for` is the free_ends_at they
-- belong to, so moving the date voids them. The primary key serves the foreign
-- key and the job's lookup by tenant.
CREATE TABLE IF NOT EXISTS tenant_free_month_warnings (
    tenant_id   uuid PRIMARY KEY REFERENCES tenants (id) ON DELETE CASCADE,
    stage       smallint NOT NULL,
    warned_at   timestamptz NOT NULL,
    warned_for  timestamptz NOT NULL
);
ALTER TABLE tenant_free_month_warnings ENABLE ROW LEVEL SECURITY;

-- Sign-up asks "did a deleted account with this email or phone already have its
-- free month?". Email is indexed by migration 090; this is the phone side. The
-- expression must match app/free_signup.py exactly.
CREATE INDEX IF NOT EXISTS ix_deleted_accounts_phone_last10
    ON deleted_accounts (right(regexp_replace(coalesce(phone, ''), '\D', '', 'g'), 10));
