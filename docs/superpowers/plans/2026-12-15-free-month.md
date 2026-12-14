# Free month implementation plan

**Goal:** one free month, then pay or the store is locked and later deleted.
**Spec:** docs/superpowers/specs/2026-12-15-free-month-design.md (approved).
**Execution:** inline in one session. Nothing is committed or deployed until asked.

## Constraints

- Locked = `plan == "free"` and `free_ends_at <= now`. NULL never locks.
- Month 30 days; locked 7 days, or 30 if ever paid; cap 50 deletions per run.
- Schema only through `migrations/096_free_month.sql`; the owner runs it.
- Tests run on the live database, so database tests wait for the migration.

## Review focus

1. Paid merchant with an old `free_ends_at`: never locked, never deleted.
2. Payment sent, not confirmed: never deleted.
3. Deadline passes while a public page is cached: cache must not outlive it.
4. Warning email fails to send: no deletion.
5. Locked owner calling an API directly (dashboard, MCP, public checkout).

## Tasks

1. **Rules and column.** Migration 096 (column, warnings table, indexes),
   `Tenant.free_ends_at`, `app/free_month.py` (`is_locked`, `delete_on`,
   `open_condition`, cached `lock_of`, `forget`), pure tests.
2. **Lock.** `get_principal` refuses locked tenants outside `/auth`, `/billing`,
   `/help`, `/platform`; MCP; `_find_published_site`; cache TTL cap; `/edge/route`
   returns `locked`; router serves the closed page (node test).
3. **Entry points.** Sign-up sets the date; no second free month for a deleted
   account's email or phone; lapse sets `free_ends_at = now`; superadmin reads
   and edits the date; `GET /billing/free-month`.
4. **Worker.** `app/free_month_sweep.py` replaces the inactivity and unactivated
   jobs; `FREE_MONTH_DELETION`; emails; launch announcement script.
5. **Dashboard.** Lock screen, last-7-days bar, superadmin date field, wording.
6. **Landing and AI text.** "1 month free", English and Bangla.
7. **Verify.** Pure and node tests, imports, `tsc --noEmit`; list what needs the
   migration.
