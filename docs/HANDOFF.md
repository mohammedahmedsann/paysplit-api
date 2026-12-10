# PaySplit API — Living Engineering Handoff

**Last Updated:** 2026-12-10  
**Repository / Path:** `/home/munaray/paysplit-api`  
**Current Milestone:** Milestone 4 **COMPLETE** — All 4 Milestones Implemented & Verified  
**Living Product Docs:** `docs/paysplit-api-docs.md` *(PDF build deferred until requested)*

---

## 1. Locked-In Stack & Non-Negotiable Rules

### Stack (No Alternatives / No Paid Tools)
- **API Framework:** FastAPI (Python 3.12.3, `.venv`)
- **Database:** Supabase PostgreSQL (`sqlalchemy` + `psycopg[binary]` + `alembic`) — *no SQLite in `app/`*
- **Queue & Scheduler:** Celery + Celery Beat backed by Upstash Redis (`rediss://` TLS, `worker_send_task_events=False`, `task_send_sent_event=False`, `task_acks_late=True`, `worker_prefetch_multiplier=1`)
- **Auth & Security:** FastAPI JWT (`pyjwt`, access + refresh sessions in DB) + Argon2id (`pwdlib[argon2]`, `time_cost=2, memory_cost=19456, parallelism=1`) + `slowapi` rate limiting
- **Transactional Email:** Resend HTTP API (`EMAIL_FROM="PaySplit <onboarding@resend.dev>"`) via Celery task
- **KYC + Liveness (Nigeria):** Dojah sandbox behind `VerificationProvider` port + region router
- **Payments (Nigeria):** Paystack test mode behind `PaymentProvider` port
- **PDF Generation:** `fpdf2` (for receipts/statements) and `pandoc` + headless `google-chrome` (`docs/build_pdf.py` for progressive docs)
- **Hosting Target:** Render

### API & Domain Invariants
1. **`application/json` everywhere:** All API request and response payloads strictly use `application/json` (including login/auth). Only explicit receipt/statement file downloads return `application/pdf` or `text/csv`.
2. **Integer minor units only:** All money amounts stored as `BigInteger` minor units (`kobo` for `NGN`), explicit currency, zero floats.
3. **Double-entry ledger:** Every movement writes balanced `journal_entries` + `ledger_lines` (`SUM(debit) == SUM(credit)`). Balances are derived authoritatively from `ledger_lines`, never mutated in place. Reversals post compensating entries.
4. **Provider-agnostic core:** Split engine, double-entry ledger, and scheduler never import Dojah or Paystack SDKs directly.
5. **Onboarding & KYC gate:**
   - Email verification required before `PATCH /api/v1/users/me/profile` (`country`, `phone_number`).
   - Verified-email users can configure Wallets, Beneficiaries, and draft Split Rules, but **backend blocks** activating/executing splits, provisioning virtual salary accounts, and initiating transfers until `kyc_status == approved`.
6. **Split engine rules (PRD v1.2):**
   - **1 rule per destination** (each Wallet or Beneficiary has at most one split rule).
   - Ascending `priority` (`1` = highest to `10` = lowest); equal priority tie-breaks by earlier `created_at`.
   - **Percentage rules** always calculate from the **original confirmed salary amount** (base does not shrink as higher-priority rules run).
   - **Insufficient funds:** No partial rule execution — if remaining funds < rule's requested amount, mark `Skipped — Insufficient Funds` and continue evaluating subsequent rules.
   - **Remainder:** Unallocated funds remain in the dedicated salary collection account.
   - **Trigger rule:** `expected_salary_day` (`1..31`, clamped to month-end) is an estimate only and **never triggers splits**. Automatic splits run only on confirmed incoming salary pay-in; manual `Run Now` evaluates only currently unallocated available funds.

---

## 2. What Has Been Completed

### Phase 0 — Project Setup, Live Infra & Progressive Docs
- Scaffolded `/home/munaray/paysplit-api` with `.venv` (Python 3.12.3) and installed dependencies from `requirements.txt`.
- Verified live cloud connections from `.env`:
  - **Supabase PostgreSQL:** `SELECT 1 -> 1` (connected)
  - **Upstash Redis:** `PING -> True` (connected)
  - **Resend:** `RESEND_API_KEY` configured
- Created progressive documentation system in `docs/`:
  - `docs/paysplit-api-docs.md` (currently at v0.2.0)
  - `docs/style.css` & `docs/build_pdf.py`
- Built premium, HTML-escaped email templates (`app/services/email_templates.py`), Resend HTTP client (`app/services/email.py`), and Celery email task (`app/worker/tasks/email.py`) for all 7 PRD email types:
  - Welcome/email verification, password reset, KYC result, salary received, disbursement receipt, failed-transfer alert, monthly split summary.
- Verified earlier baseline test suite (`8 passed` across health, security/Argon2/JWT, Celery eager heartbeat, and email templates).

### Milestone 1 — Core Models, Ledger, Audit Log & Auth/Onboarding (**COMPLETE**)
- **ORM Models (`app/models/`):**
  - `user.py`: `User`, `UserSession` (refresh token tracking/revocation), `OneTimeToken` (hashed 6-digit verification/reset codes), `UserRole`, `KycStatus`, `TokenPurpose`
  - `audit.py`: `AuditLog`
  - `ledger.py`: `LedgerAccount`, `JournalEntry`, `LedgerLine`
- **Services (`app/services/`):**
  - `ledger.py`: `get_account_balance`, `get_or_create_system_account`, `post_journal_entry` (enforces `debits == credits`, `idempotency_key`, deterministic `SELECT ... FOR UPDATE` account locking, non-negative user account balances, currency matching)
  - `audit.py`: `record_audit_log`
- **Auth & Onboarding Routes (`app/api/`):**
  - `deps.py`: `get_current_user`, `require_verified_email`, `require_kyc_approved`, `require_admin`
  - `routes/auth.py`: `/api/v1/auth/register`, `/verify-email`, `/resend-verification`, `/login`, `/refresh`, `/logout`, `/forgot-password`, `/reset-password` (all `application/json`, rate-limited via `slowapi`)
  - `routes/users.py`: `/api/v1/users/me`, `/api/v1/users/me/profile` (requires verified email, normalizes `NG` phone numbers to `+234...`)
- **Alembic & Verification:**
  - Initialized `alembic/` (`alembic/env.py` wired to `settings.database_url` and `Base.metadata`).
  - Generated and applied initial migration `a5cc33503d47_initial_core_auth_audit_and_ledger_.py` to live Supabase PostgreSQL (`alembic upgrade head`).
  - Verified full Milestone 1 test suite (`pytest -v -W error`): **11 passed in 1.59s** with zero warnings (`httpx2` installed in `.venv` for Starlette `TestClient`).

### Milestone 2 — Provider-Agnostic KYC (Dojah) & Salary Collection Account (Paystack) (**COMPLETE**)
- **Models & Migration (`app/models/`):**
  - `kyc.py`: `KycVerification` (stores normalized KYC status, `identifier_last4`, SHA-256 `identifier_hash`, `liveness_passed`, `liveness_score`, `provider_reference`, and provider payload)
  - `salary.py`: `SalaryAccount` (1 dedicated virtual salary collection account per user linked to `SALARY_COLLECTION` `LedgerAccount`) and `WebhookEvent` (replay protection via `(provider, event_id)` unique constraint)
  - Applied Alembic migration `e86de8989f55_add_kyc_salary_account_and_webhook_.py` to Supabase PostgreSQL (`alembic upgrade head`).
- **Ports & Adapters (`app/integrations/`):**
  - `kyc/base.py`, `kyc/dojah.py`, `kyc/router.py`: `VerificationProvider` protocol + `DojahVerificationAdapter` (NIN or BVN lookup + selfie liveness check + HMAC-SHA256 webhook verification) + country region router (`NG` -> Dojah)
  - `payments/base.py`, `payments/paystack.py`: `PaymentProvider` protocol + `PaystackPaymentAdapter` (dedicated virtual account provisioning, bank listing/resolution, transfer recipients/transfers, HMAC-SHA512 webhook verification)
- **Services & Endpoints (`app/services/`, `app/api/routes/`):**
  - `kyc.py` (`GET /api/v1/kyc/status`, `POST /api/v1/kyc/verify`) with Resend KYC result email dispatch
  - `salary_account.py` (`GET /api/v1/salary-account`, `POST /api/v1/salary-account/provision`, `PUT /api/v1/salary-account/expected-salary-day` with month-end clamping for days `29..31`)
  - `webhooks.py` (`POST /api/v1/webhooks/dojah`, `POST /api/v1/webhooks/paystack` crediting `SalaryAccount` via double-entry ledger on confirmed `charge.success` + sending salary received email)
- **Verification:** `pytest -v -W error` -> **15 passed in 3.27s**.

### Milestone 3 — Wallets, Beneficiaries, Split Rules, Split Engine & Celery Execution (**COMPLETE**)
- **Models & Migration (`app/models/`):**
  - `wallet.py`: `Wallet` (backed by dedicated `WALLET` `LedgerAccount`, optional `target_amount_kobo`, `is_archived`)
  - `beneficiary.py`: `Beneficiary` (resolved bank account, masked display, `provider_recipient_code`)
  - `split.py`: `SplitRule` (DB unique constraint enforcing 1 rule per wallet/beneficiary, priority `1..10`, `percentage_bps` / `fixed_amount_kobo`), `SplitRun`, `SplitExecutionItem`, `PayoutTransfer`
  - Applied Alembic migration `c9b937efd75b_add_wallets_beneficiaries_split_rules_.py` to Supabase PostgreSQL (`alembic upgrade head`).
- **Services & Worker (`app/services/`, `app/worker/tasks/`):**
  - `split_engine.py`: `execute_split_run` — deterministic priority + `created_at` ordering, percentage calculated from original `base_amount_kobo`, skip-on-insufficient-funds (no partial fulfillment), remainder stays in `SalaryAccount`, immediate double-entry wallet allocations and beneficiary payout reserves.
  - `payouts.py` & `worker/tasks/payouts.py`: `execute_payout_transfer` Celery task with backoff retries, `reverse_failed_payout` compensating double-entry reversal, `finalize_payout_from_webhook`, and Resend disbursement receipt / transfer alert emails.
  - Hooked automatic split execution into `credit_salary_account` (triggered on confirmed Paystack `charge.success` webhook) and `transfer.success`/`transfer.failed`/`transfer.reversed` handlers in `webhooks.py`.
- **Routes (`app/api/routes/`):**
  - `wallets.py`: CRUD + `POST /api/v1/wallets/{wallet_id}/transfer-to-salary`
  - `beneficiaries.py`: `GET /api/v1/beneficiaries/banks`, `GET/POST /api/v1/beneficiaries`, `DELETE /api/v1/beneficiaries/{beneficiary_id}`
  - `splits.py`: `GET/POST/PATCH/DELETE /api/v1/splits/rules` (drafts allowed pre-KYC, activation KYC-gated, 1 rule per destination), `POST /api/v1/splits/run-now`, `GET /api/v1/splits/runs`
- **Verification:** `pytest -v -W error` -> **18 passed in 5.43s**.

### Milestone 4 — Dashboard, History, Receipts/Statements, Notifications, Admin & Deployment (**COMPLETE**)
- **Models & Migration (`app/models/`):**
  - `notification.py`: `Notification` (in-app activity alerts with `is_read`, `read_at`, `metadata_json`)
  - `user.py`: Added `email_notifications_enabled` and `in_app_notifications_enabled` booleans
  - Applied Alembic migration `a2645990c885_add_notifications_and_user_notification_.py` to Supabase PostgreSQL (`alembic upgrade head`).
- **Reporting, Dashboard & Notifications (`app/services/`, `app/api/routes/`):**
  - `dashboard.py`: `GET /api/v1/dashboard` (derived balances, counts, setup prompts, recent runs & transactions)
  - `reporting.py` & `transactions.py`: `GET /api/v1/transactions` (filterable/paginated), `GET /api/v1/transactions/{id}`, `GET /api/v1/transactions/{id}/receipt` (`application/pdf` via `fpdf2`), `GET /api/v1/statements?format=csv|pdf`
  - `notifications.py` & `users.py`: `GET /api/v1/notifications`, `POST /api/v1/notifications/{id}/read`, `POST /api/v1/notifications/read-all`, `PATCH /api/v1/users/me/notifications`
  - `worker/tasks/summaries.py`: `send_monthly_split_summaries` scheduled on Celery Beat (`1st of month 08:00 UTC`)
- **Admin APIs (`app/api/routes/admin.py`, `require_admin`):**
  - `GET /api/v1/admin/overview`, `GET /api/v1/admin/users`, `GET /api/v1/admin/users/{user_id}`, `GET /api/v1/admin/transactions`, `POST /api/v1/admin/pay-ins`, `GET /api/v1/admin/pay-ins`
- **Deployment & Artifacts:**
  - Added `render.yaml` (FastAPI Web + Celery Worker + Celery Beat), exported `docs/openapi.json`, and wrote `docs/curl-examples.md`.
- **Verification:** `pytest -v -W error` -> **19 passed in 6.75s**.
