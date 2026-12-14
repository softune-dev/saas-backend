# One free month, then pay or be deleted

Date: 2026-12-15. Status: waiting for approval.

## Why

Free is currently "free as long as you're active", so a store never has a reason
to pay. The goal is **more stores paying**: one free month, then a deadline.

## The rules

| When | Free store | Paid store that stops paying |
|---|---|---|
| Start | Day 0, sign-up, today's Free limits | Renewal date passes, 7 days of grace (as today) |
| Lock | Day 30 | Grace ends |
| Delete | Day 37 (7 days locked) | 30 days locked |
| Emails | Day 23, 27, 30 (locked), 36 | At lock, 7 days and 1 day before deletion |

- **The month** has exactly today's Free limits: 10 products, 50 orders, 100 MB,
  5 AI requests a day, no bKash or Nagad.
- **Locked dashboard:** the owner can log in, but sees only the lock screen with
  the deletion date, the plans and the payment form. Help tickets and logout work.
- **Locked storefront:** customers see none of the shop, on the subdomain and on
  a custom domain. Every page shows "This shop is temporarily closed" in Bangla
  and English, without saying why. No orders, on WhatsApp or otherwise.
- **Payment sent, not yet confirmed:** stays locked, says the payment is being
  checked, and is never deleted while the claim is pending.
- **Deletion:** store, pages, products, orders, customers and uploaded images.
  As today, the owner goes to Contacts and a deleted-account record is kept
  (settings and products, no orders or shoppers).
- **Current Free stores:** a fresh 30 days from the day this goes live, plus an
  email explaining the change. Superadmin and demo accounts have no deadline.
- **Paying at any point before deletion** unlocks everything at once.

## Approaches considered

1. **An end date on each store, plan stays `free`** (chosen). Limits, upgrades
   and reports keep working; a store can be extended by moving its date.
2. Bring back the old `trial` plan. It carries Starter features and every
   `free` check would need revisiting.
3. Count 30 days from sign-up with no new column. No extensions, and current
   stores would lock by their old sign-up date.

## How

- `tenants.free_ends_at` (new, nullable). Empty means no deadline, so anything
  unexpected is kept. **Locked** = plan is `free` and the date has passed. It is
  worked out on each request, so locking does not depend on the worker.
- The server enforces the lock on every dashboard, AI and MCP route, not just
  the screen. Superadmins pass.
- **Storefront lock, at the router.** Every shop request already passes through
  `deploy/aws/storefront-router`, which asks `GET /edge/route` about the host.
  That answer gains `locked`, and the router serves the closed page itself
  (503, `no-store`, so search engines treat it as temporary). No template
  changes, and cached template pages cannot slip past. It takes effect within
  about a minute, both locking and unlocking.
- The public API (`/public/site/...`: pages, products, checkout, contact,
  assistant) refuses a locked store too, so calling it directly does not work.
- A lapsed paid store goes to `free` with `free_ends_at` = now.
- Delete date: `free_ends_at` + 7 days, or + 30 if they have ever paid.
- A new worker job replaces both old deletion jobs (7-day empty store and 30-day
  idle store), which are removed.
- **Safety, carried over from the old jobs:** `FREE_MONTH_DELETION` is `off`,
  `report` or `on`; a store is deleted only after its final warning was really
  sent at least 24 hours before; the delete re-checks everything; more than 50
  due in one run deletes none and emails you (was 20, raised because one ad
  campaign can put many stores on the same day).
- Superadmin: see and change a store's free-month date.
- Dashboard: a "days left" bar during the last 7 days.
- Wording: "free forever / as long as you're active" becomes "1 month free" on
  the landing site, dashboard, emails and AI knowledge, in English and Bangla.

## Rollout

1. You run the migration (it starts the 30 days for current stores).
2. Deploy backend, dashboard and landing together, deletion on `report`.
3. Read the report, then switch to `on`. The earliest possible deletion is
   37 days after launch.

## Not included

Changing paid prices or limits, automatic payment collection, and restoring a
deleted store.

## Open question

**Can someone get a second free month after deletion?** Proposed: no. A phone
number or email from a deleted account can't open another free store; they are
asked to contact you and pay.
