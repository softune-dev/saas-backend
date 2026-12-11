# Landing update map

Audited 26 Nov 2026 against `app/plans.py`, the Free plan spec, and the git history of
the backend, dashboard, three themes and landing. We work through the steps in order.
Each step is shown to Kallol before it is pushed.

Status: `[ ]` not started, `[~]` in progress, `[x]` live.

## Wrong on the live site today

| Where | Site says | Truth |
|---|---|---|
| Pricing cards (EN and BN), `lib/pricing-data.ts` | Starter 15, Growth 80, Business 120 AI credits a day (450 / 2,400 / 3,600 a month) | 30, 100, 150 a day |
| `public/llms.txt` line 19 | Business has up to 3 storefronts | 2 |
| Pricing cards and `llms.txt` | Monthly or yearly only | 1, 3, 6 and 12 months are sold |
| Starter card | Does not list custom domain, SEO and pixels, customers, POS, theme switching, no badge, eCourier | Starter includes all of them |

Checked and correct: TikTok is not claimed as server-side; Claude connector says
"Coming soon". The 7-day trial wording is still true until the Free plan is switched on.

## Prices (total taka charged)

| | 1 month | 3 months | 6 months | 12 months |
|---|---|---|---|---|
| Starter | 499 | 1,425 | 2,694 | 4,788 |
| Growth | 1,499 | 4,275 | 8,094 | 14,388 |
| Business | 3,999 | 11,397 | 21,594 | 38,388 |
| Per month | 499 / 1,499 / 3,999 | 475 / 1,425 / 3,799 | 449 / 1,349 / 3,599 | 399 / 1,199 / 3,199 |

## Part A: can go live before the Free plan

- [~] **A1. Pricing rebuild** (built on landing branch `landing-update`, not pushed) (home and `/pricing`, EN and BN). Period switch for 1, 3, 6 and
  12 months; per-month price, total charged and saving; corrected limits and feature
  lists. Built so the Free card is added at launch without another redesign.
- [~] **A2. Plan comparison table** (built, not pushed) under pricing. Every row from `app/plans.py` and the
  spec table: products, storage, orders, stores, AI per day, events, analytics, customers,
  POS, SEO and pixels, domain, fraud controls, payments, couriers, theme switching, badge.
  Price for each period. Phone layout that stays readable. The existing "SoftuneBD vs
  others" table is a separate section; keep it unless Kallol says otherwise.
- [~] **A3. Changelog** (six entries added on `landing-update`, not pushed).
- [ ] **A4. Feature bento.** Built on the `bento` branch. Blocked from going live by its
  Free tile: either wait for launch, or put a temporary sixth tile in its place.
- [~] **A5. Feature pages** (done in local, not pushed; payments, POS and Softune Pay got plan notes only). New: storefront chat assistant. Update: orders (item photos,
  delete), marketing tracking (richer Meta events), payments and Softune Pay, courier,
  store sale, themes (search, stock and sale prices). Every claim checked in code first.
- [~] **A6. Help content** (done in local, not pushed; Bangla FAQ and docs included). Documentation articles and FAQ: chat assistant, paying for
  several months, deleting records, Sign in with Google, Meta tracking.
- [~] **A7. SEO files** (`llms.txt`, schema, titles updated with the above; sitemap builds from the data files). `llms.txt`, price data in `lib/schema.ts`, page titles and
  descriptions, sitemap entries for new pages.

## Changelog entries to add

The site's last entry is v3.5.0, 12 Nov 2026 (Softune Pay). Dates below are from the
commit history, except billing, which is the day it was deployed. Re-check each before
writing. Left out on purpose: admin-only work, tests, demo-store data, internal tracking.

| Version | Date | Entry | Contents |
|---|---|---|---|
| v3.6.0 | 12 Nov | Better store search, fairer delivery charge | Live results while typing, first variant pre-selected, delivery charged once per order, same receipt on every theme |
| v3.7.0 | 13 Nov | Sign in with Google | Log in and sign up with Google (confirmed switched on) |
| v3.8.0 | 20 Nov | Tidier orders and records | Product photo on order lines; delete orders, customers, abandoned checkouts, inquiries, notifications, Softune Pay records |
| v3.9.0 | 21 Nov | A chat assistant for your store | Answers shoppers from store details (on by default; the merchant can turn it off), unanswered-question list, AI answer drafts, live previews in settings, better Meta events, variant stock and sale prices on the store, products in the sitemap, WhatsApp button uses the store's number |
| v3.10.0 | 25 Nov | More room on every paid plan | AI credits 15/80/120 to 30/100/150 a day; Growth 200 to 500 products, Business unlimited; Starter can switch themes |
| v4.0.0 | 26 Nov | Pay for 3, 6 or 12 months and save | New periods and prices; unused time is carried over by value when changing plans |
| launch | launch day | The Free plan | Written at launch |

## Part B: the Free plan (done in local on 26 Nov, ships with the rest)

No launch switch: local shows the final site.

- [~] **B1. Pricing and comparison** show Free.
- [~] **B2. Trial wording** replaced across the site (blog posts about competitors' trials left).
- [ ] **B3. Sign-up flow:** copy changed; steps and the required WhatsApp number not yet checked.
- [~] **B4. Legal and honesty:** FAQ and two new Terms sections. Privacy not changed. The Terms
  effective date still says 18 Aug; Kallol to review the wording and set the date.
- [~] **B5. Search and AI files:** `llms.txt`, schema, titles and descriptions.
- [~] **B6. Changelog** v5.0.0 (dated 26 Nov: set the real release date before pushing) and the
  headline label. Bento Free tile already built.
- [ ] **B7. Checklist for Kallol:** ChatGPT directory, Meta ads, social profiles. The sign-up
  Meta event is still named "Free trial" (`agent-onboarding.tsx`); ad reports may filter on it.

## Backend work this landing depends on (project 5, NOT built yet)

- Sign-up still creates a 7-day trial; it must create a Free account.
- The inactivity deletion job and its warning emails (the FAQ and Terms now describe them).
- Existing trials become Free; trial code and the trial deletion job are removed.
- `FREE_PLAN_ENABLED` is still off.

## Decided on 26 Nov

- Priority email support (Growth) and Account Manager (Business) are real: keep them.
- Leave the feature bento as it is.
- Carrybee is being worked on: keep its logo, and never say coming soon or similar.
- Finish all landing work and the admin first, then push everything as one version.
  Landing comes first; admin (project 4) can follow.
- Local shows the final production version. Nothing is hidden or held back until launch.

## Found while building

- The feature page layout never renders `introTitle`, `introDesc` or `extraDesc`, so that text
  is invisible on every feature page (old behaviour). Plan notes use the new `planNote` line.

- Starter and Growth get the same analytics in code (`full_analytics`), so the pages no
  longer call Growth's "Advanced".
- The live chat bento tile stays parked.
