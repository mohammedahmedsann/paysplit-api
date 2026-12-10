# PaySplit API — Project Documentation

**Project:** `paysplit-api`  
**Framework:** FastAPI (Python 3.12.3)  
**Document Version:** 1.0.0 (All Milestones Complete — Dashboard, Reporting, Notifications, Admin & Deployment)  
**Last Updated:** 2026-12-10

> This is a living document updated progressively as new modules, endpoints, database models, and integrations are added to **PaySplit API**.

---

## Changelog

| Version | Date | Milestone | Summary |
| --- | --- | --- | --- |
| 0.1.0 | 2026-12-09 | Initial Setup | Scaffolded FastAPI project, virtual environment, configuration, health check route, and pytest suite. |
| 0.2.0 | 2026-12-09 | Architecture & Live Config | Added Supabase PostgreSQL session layer, Argon2id (`pwdlib`) + JWT security, Upstash-tuned Celery worker/Beat setup, `application/json` API contract standard, and finalized stack choices. |
| 0.3.0 | 2026-12-10 | Milestone 1 Complete | Implemented User/Session/Token, AuditLog, and Double-Entry Ledger models & services; `application/json` auth/onboarding endpoints with Resend + `slowapi`; applied Alembic migration `a5cc33503d47` to Supabase PostgreSQL; verified 11/11 tests passing (`-W error`). |
| 0.4.0 | 2026-12-10 | Milestone 2 Complete | Added `KycVerification`, `SalaryAccount`, and `WebhookEvent` models + migration `e86de8989f55`; built provider-agnostic `VerificationProvider` (`DojahVerificationAdapter` + region router) and `PaymentProvider` (`PaystackPaymentAdapter`); implemented KYC, salary account, and signed webhook routes; verified 15/15 tests passing (`-W error`). |
| 0.5.0 | 2026-12-10 | Milestone 3 Complete | Added `Wallet`, `Beneficiary`, `SplitRule`, `SplitRun`, `SplitExecutionItem`, and `PayoutTransfer` models + migration `c9b937efd75b`; built deterministic priority split engine, Celery payout execution with compensating reversals, and wallets/beneficiaries/splits routes; verified 18/18 tests passing (`-W error`). |
| 1.0.0 | 2026-12-10 | Milestone 4 Complete | Added `Notification` model & user preferences + migration `a2645990c885`; built Dashboard, Transaction History, `fpdf2` PDF receipts, CSV/PDF statements, Admin APIs, Celery Beat monthly summary, `render.yaml`, `docs/openapi.json`, `docs/curl-examples.md`, and Tool-Choice Writeup; verified 19/19 tests passing (`-W error`). |

---

## 1. Initial FastAPI Setup

### 1.1 Overview

`paysplit-api` is a modular FastAPI backend located at `/home/munaray/paysplit-api`. It powers the PaySplit web and mobile clients with authentication, regional KYC + liveness gating, dedicated virtual salary collection accounts, deterministic priority-ordered split execution, a double-entry ledger, automated background jobs, receipts/statements, and admin tooling.

### 1.2 Current Directory Structure

```text
paysplit-api/
├── .env.example                    # Environment template (Supabase, Upstash, JWT, Resend, Paystack, Dojah)
├── .gitignore                      # Git exclusions (.venv, __pycache__, .env, etc.)
├── .venv/                          # Isolated Python 3.12.3 virtual environment
├── README.md                       # Quick-start commands
├── pyproject.toml                  # Project metadata & pytest configuration
├── requirements.txt                # Pinned/minimum Python dependencies
├── app/
│   ├── __init__.py
│   ├── main.py                     # FastAPI application factory (create_app) & root route
│   ├── core/
│   │   ├── __init__.py
│   │   ├── config.py               # Pydantic BaseSettings configuration
│   │   └── security.py             # Argon2id password hashing & JWT token utilities
│   ├── db/
│   │   ├── __init__.py
│   │   ├── base.py                 # SQLAlchemy DeclarativeBase
│   │   └── session.py              # Engine & SessionLocal (Supabase PostgreSQL)
│   ├── worker/
│   │   ├── __init__.py
│   │   ├── celery_app.py           # Celery + Beat configured for Upstash Redis (TLS)
│   │   └── tasks/
│   │       ├── __init__.py
│   │       └── system.py           # Heartbeat task
│   └── api/
│       ├── __init__.py
│       └── routes/
│           ├── __init__.py
│           └── health.py           # Health check router
├── docs/
│   ├── paysplit-api-docs.md        # Living Markdown source
│   ├── paysplit-api-docs.pdf       # Compiled PDF documentation
│   ├── style.css                   # PDF print stylesheet
│   └── build_pdf.py                # Script to rebuild the PDF from Markdown
└── tests/
    ├── test_health.py              # Root & health endpoint tests
    └── test_security_and_worker.py # Argon2id, JWT & Celery eager execution tests
```

### 1.3 Environment & Installed Dependencies

An isolated virtual environment was created at `.venv` using **Python 3.12.3** (`python3 -m venv .venv`). Core packages installed from `requirements.txt`:

| Package | Purpose |
| --- | --- |
| `fastapi` (`0.166.0`) | REST API framework & OpenAPI 3.1 schema generation |
| `uvicorn[standard]` (`0.56.0`) | ASGI server |
| `pydantic-settings` (`2.16.4`) | Typed environment configuration |
| `sqlalchemy` (`2.1.10`) + `psycopg[binary]` (`3.3.10`) | ORM, transactions, row-level locking (`SELECT ... FOR UPDATE`), PostgreSQL driver |
| `alembic` (`1.20.1`) | Schema migrations |
| `celery` (`5.7.0`) + `redis` (`8.2.0`) | Async worker & Beat scheduler backed by Upstash Redis |
| `pyjwt` (`2.15.1`) + `pwdlib[argon2]` (`0.4.2`) | Signed JWT sessions & Argon2id password hashing |
| `slowapi` (`0.1.10`) | Rate limiting on auth and sensitive endpoints |
| `fpdf2` (`2.9.0`) | Lightweight pure-Python PDF receipt & statement generation |
| `pytest` (`9.2.0`) + `httpx` (`0.29.0`) | Automated test suite |

---

## 2. System Architecture & Tool-Choice Rationale

### 2.1 Technology & Free-Sandbox Stack

| Layer | Selected Tool / Sandbox | Rationale |
| --- | --- | --- |
| **API Framework** | FastAPI (Python 3.12) | Automatic OpenAPI spec for web & mobile teams, strict Pydantic validation, fast iteration. |
| **Database** | **Supabase PostgreSQL** | Full ACID transactions and row-level locking (`SELECT ... FOR UPDATE`) to prevent race conditions and double-spending; zero local DB overhead. |
| **Queue & Scheduler** | **Celery + Beat + Upstash Redis** | Offloads outbound transfers, webhook processing, retries, provider reconciliation, and reminder emails. Tuned to conserve Upstash Redis commands (`worker_send_task_events=False`, `task_send_sent_event=False`, 15-min heartbeat). |
| **Auth & Password Hashing** | **FastAPI JWT + Argon2id (`pwdlib`) + Resend** | Argon2id is the OWASP-recommended memory-hard hashing standard (tuned at `time_cost=2`, `memory_cost=19456`, `parallelism=1`). Email verification & password resets use real transactional emails via Resend. |
| **KYC + Liveness (Nigeria)** | **Dojah** (sandbox) | Supports Nigeria NIN/BVN verification and liveness checks behind a provider-agnostic port. |
| **Payments (Nigeria)** | **Paystack** (test mode) | Supports dedicated virtual accounts / simulated pay-in, bank account resolution, transfer recipients, payouts, and HMAC-SHA512 signed webhooks. |
| **Transactional Email** | **Resend** | Real email delivery for verification codes/links, KYC updates, disbursement receipts, and failed-transfer alerts. |
| **Hosting** | **Render** | Hosts the FastAPI web service and worker processes connected to Supabase PostgreSQL and Upstash Redis. |

### 2.2 API Contract Standard (`application/json`)

For consistency across both web and mobile clients:
- **All API endpoints strictly accept and return `application/json`** (including authentication endpoints such as login, registration, token refresh, and password reset—no form-urlencoded auth payloads).
- Only explicit file-download endpoints (such as downloadable PDF receipts and CSV/PDF account statements) return binary/document media types (`application/pdf`, `text/csv`).

### 2.3 Provider-Agnostic Ports & Adapters

To keep core financial logic independent of any third-party SDK:
- **`VerificationProvider` port**: Exposes `start_kyc()`, `get_status()`, and `handle_webhook()`, selected via a **region router** (Nigeria -> `DojahAdapter`), mapping provider statuses into normalized states (`not_started`, `in_progress`, `pending_review`, `action_required`, `approved`, `rejected`, `re_verification_required`).
- **`PaymentProvider` port**: Exposes `provision_virtual_account()`, `resolve_account()`, `create_recipient()`, `initiate_transfer()`, `verify_transaction()`, and `handle_webhook()`, mapping responses to normalized statuses (`pending`, `success`, `failed`, `retrying`).
- **Vendor-independent core**: The split engine, double-entry ledger, and scheduler depend only on internal domain interfaces, never vendor SDKs.

### 2.4 Core Financial & Business Rules

1. **Integer Minor Units**: All monetary amounts are stored as integer minor units (`kobo` for `NGN`) with explicit currency—no floating-point money.
2. **Double-Entry Ledger**: Every financial movement writes balanced `journal_entries` and `ledger_lines` (debits = credits). Account balances (Salary Collection Account, Wallets, External Clearing) are derived authoritatively from the ledger; reversals post compensating entries rather than mutating history.
3. **Onboarding & KYC Gate**:
   - Email verification is required before profile setup (`country`, `phone_number`).
   - Verified-email users may configure Wallets, Beneficiaries, and draft Split Rules, but backend authorization blocks activating/executing split rules, provisioning virtual salary accounts, and initiating transfers until KYC + liveness is `approved`.
4. **Split Rules & Execution**:
   - Each Wallet or Beneficiary can have **at most one** split rule.
   - Rules run in ascending `priority` order (`1` highest to `10` lowest; equal priority tie-breaks by earlier `created_at`).
   - **Percentage rules** compute against the **original confirmed salary amount** before any rules execute.
   - **Insufficient funds**: If remaining funds cannot cover a rule's full requested amount, the rule is marked `Skipped — Insufficient Funds` (never partially executed) and evaluation continues to lower-priority rules.
   - **Remainder**: Any unallocated funds remain in the dedicated salary collection account.
   - **Trigger model**: Expected salary day (`1..31`, clamped to month-end) is an estimate only and **never triggers splits**. Automatic splits run only upon confirmed incoming salary pay-in; manual `Run Now` evaluates only currently unallocated available funds.
5. **Idempotency & Reconciliation**: Unique references and idempotency keys guard pay-ins, split runs, and external transfers. Pending/uncertain provider outcomes are reconciled before retrying.

---

## 3. Current Live Configuration Details

### 3.1 Database Layer (`app/db/session.py`)

`SessionLocal` connects directly to **Supabase PostgreSQL** via `psycopg` with `pool_pre_ping=True`, `pool_recycle=300`, `pool_size=5`, and `max_overflow=10`.

### 3.2 Security Utilities (`app/core/security.py`)

- **Password hashing**: `Argon2Hasher(time_cost=2, memory_cost=19456, parallelism=1)` via `pwdlib`.
- **JWT**: Signed `HS256` tokens via `pyjwt` supporting explicit `type` (`access`, `refresh`, `verify_email`, `reset_password`) and role claims.

### 3.3 Celery & Upstash Redis (`app/worker/celery_app.py`)

- Automatically attaches `ssl_cert_reqs=ssl.CERT_REQUIRED` when `REDIS_URL` uses `rediss://` (Upstash TLS).
- Enables `task_always_eager` for deterministic unit tests.
- Sets `task_acks_late=True` and `worker_prefetch_multiplier=1` for safe task processing, while disabling task event broadcasts (`worker_send_task_events=False`, `task_send_sent_event=False`) to minimize Upstash Redis command usage.

### 3.4 Verification & Tests

Latest verified test run:

```bash
pytest -v -W error
```

- `tests/test_auth_and_onboarding.py::test_full_auth_onboarding_and_session_lifecycle` — **PASSED**
- `tests/test_email_templates.py::test_welcome_verification_template_escapes_html` — **PASSED**
- `tests/test_email_templates.py::test_all_prd_transactional_templates_render` — **PASSED**
- `tests/test_email_templates.py::test_celery_email_task_dispatches_via_resend` — **PASSED**
- `tests/test_health.py::test_read_root` — **PASSED**
- `tests/test_health.py::test_health_check` — **PASSED**
- `tests/test_ledger.py::test_double_entry_deposit_allocation_reversal_and_idempotency` — **PASSED**
- `tests/test_ledger.py::test_ledger_rejects_unbalanced_and_overdraft_entries` — **PASSED**
- `tests/test_security_and_worker.py::test_argon2_password_hashing` — **PASSED**
- `tests/test_security_and_worker.py::test_jwt_roundtrip` — **PASSED**
- `tests/test_security_and_worker.py::test_celery_eager_heartbeat` — **PASSED**
- Result: **11 passed** in `1.59s` with **0 warnings**.

---

## 4. Milestone 1 — Auth, Onboarding, Audit & Ledger Endpoints

All endpoints below strictly accept and return `application/json`:

| Method | Path | Auth / Gate | Purpose |
| --- | --- | --- | --- |
| `POST` | `/api/v1/auth/register` | Public (rate-limited) | Register user, issue hashed 6-digit code, send Resend email |
| `POST` | `/api/v1/auth/verify-email` | Public (rate-limited) | Verify email with 6-digit code |
| `POST` | `/api/v1/auth/resend-verification` | Public (rate-limited) | Re-issue verification code |
| `POST` | `/api/v1/auth/login` | Public (rate-limited) | Authenticate via Argon2id, issue access + refresh JWTs |
| `POST` | `/api/v1/auth/refresh` | Refresh token | Rotate refresh session for new access + refresh tokens |
| `POST` | `/api/v1/auth/logout` | Bearer JWT | Revoke current or all refresh sessions |
| `POST` | `/api/v1/auth/forgot-password` | Public (rate-limited) | Send password reset code via Resend |
| `POST` | `/api/v1/auth/reset-password` | Public (rate-limited) | Reset password and revoke all active sessions |
| `GET` | `/api/v1/users/me` | Bearer JWT | Get profile, `kyc_status`, `onboarding_stage`, and financial eligibility |
| `PATCH` | `/api/v1/users/me/profile` | Verified Email | Set `country` (ISO-2) and `phone_number` (NG normalized to `+234...`) |

---

## 5. Milestone 2 — KYC Verification & Salary Collection Account

All endpoints below strictly accept and return `application/json`:

| Method | Path | Auth / Gate | Purpose |
| --- | --- | --- | --- |
| `GET` | `/api/v1/kyc/status` | Verified Email | Retrieve user's current `kyc_status` and latest verification attempt summary |
| `POST` | `/api/v1/kyc/verify` | Verified Email + Profile | Submit NIN or BVN + selfie liveness via region-routed `VerificationProvider` (Dojah for `NG`) |
| `GET` | `/api/v1/salary-account` | KYC Approved | Fetch provisioned virtual salary collection account, live ledger balance, and `next_expected_salary_date` |
| `POST` | `/api/v1/salary-account/provision` | KYC Approved | Idempotently provision dedicated virtual salary collection account via `PaymentProvider` (Paystack) |
| `PUT` | `/api/v1/salary-account/expected-salary-day` | KYC Approved | Set expected salary day (`1..31`, clamped to month-end; estimate only, never triggers splits) |
| `POST` | `/api/v1/webhooks/dojah` | HMAC-SHA256 | Process signed Dojah KYC status callbacks idempotently via `WebhookEvent` |
| `POST` | `/api/v1/webhooks/paystack` | HMAC-SHA512 | Process signed Paystack `charge.success` salary pay-in webhooks into the double-entry ledger |

---

## 6. Milestone 3 — Wallets, Beneficiaries, Split Rules & Payouts

All endpoints below strictly accept and return `application/json`:

| Method | Path | Auth / Gate | Purpose |
| --- | --- | --- | --- |
| `GET` / `POST` | `/api/v1/wallets` | Verified Email | List or create savings wallets backed by `WALLET` ledger accounts |
| `GET` / `PATCH` | `/api/v1/wallets/{wallet_id}` | Verified Email | Read wallet balance/progress or update name/target/archive status |
| `POST` | `/api/v1/wallets/{wallet_id}/transfer-to-salary` | KYC Approved | Move funds from a savings wallet back to the salary collection account |
| `GET` | `/api/v1/beneficiaries/banks` | Verified Email | List supported payout banks via `PaymentProvider` |
| `GET` / `POST` / `DELETE` | `/api/v1/beneficiaries` | Verified Email | List, resolve & save (masked), or deactivate payout beneficiaries |
| `GET` / `POST` / `PATCH` / `DELETE` | `/api/v1/splits/rules` | Verified Email (Activate: KYC) | Manage split rules (`1` per destination, priority `1..10`, drafts allowed pre-KYC) |
| `POST` | `/api/v1/splits/run-now` | KYC Approved | Manually run active split rules on unallocated salary account balance |
| `GET` | `/api/v1/splits/runs` | Verified Email | View split run history and per-rule execution outcomes |

---

## 7. Milestone 4 — Dashboard, History, Receipts/Statements, Notifications & Admin

| Method | Path | Auth / Gate | Format / Purpose |
| --- | --- | --- | --- |
| `GET` | `/api/v1/dashboard` | Verified Email | `application/json` — Derived balances, setup prompts, recent split runs & transactions |
| `GET` | `/api/v1/transactions` | Verified Email | `application/json` — Filterable/paginated ledger transaction history |
| `GET` | `/api/v1/transactions/{id}` | Verified Email | `application/json` — Single transaction detail with double-entry lines |
| `GET` | `/api/v1/transactions/{id}/receipt` | Verified Email | `application/pdf` — Branded PDF transaction receipt (`fpdf2`) |
| `GET` | `/api/v1/statements?format=csv\|pdf` | Verified Email | `text/csv` or `application/pdf` — Account statement export |
| `GET` / `POST` | `/api/v1/notifications`, `/read`, `/read-all` | Verified Email | `application/json` — In-app notification inbox & read tracking |
| `PATCH` | `/api/v1/users/me/notifications` | Verified Email | `application/json` — Toggle email & in-app notification preferences |
| `GET` | `/api/v1/admin/overview`, `/users`, `/transactions`, `/pay-ins` | Admin | `application/json` — Platform metrics, user inspection, and audit-logged test pay-ins |
| `POST` | `/api/v1/admin/pay-ins` | Admin | `application/json` — Trigger simulated salary deposit for a KYC-approved user |

---

## 8. Tool-Choice & Architecture Writeup

- **FastAPI (Python 3.12.3):** Chosen for strong Pydantic v2 request/response validation, native OpenAPI 3.1 schema generation, and clean dependency injection (`require_verified_email`, `require_kyc_approved`, `require_admin`, and swappable provider ports).
- **Supabase PostgreSQL + Alembic:** Provides managed ACID-compliant relational storage with row-level `SELECT ... FOR UPDATE` locking for the double-entry ledger, ensuring balanced debits/credits and concurrency safety without running local database daemons.
- **Upstash Redis + Celery / Celery Beat:** Serverless TLS Redis (`rediss://`) paired with Celery handles async transactional emails, outbound payout retries/reversals, and monthly summary scheduling while conserving free-tier Redis commands (`worker_send_task_events=False`, 15-min Beat intervals).
- **Argon2id (`pwdlib[argon2]`) + JWT:** Memory-hard password hashing (`time_cost=2, memory_cost=19456, parallelism=1`) combined with short-lived access tokens and DB-tracked refresh sessions for revocation and rotation.
- **Provider-Agnostic Ports (`VerificationProvider`, `PaymentProvider`):** Isolates Dojah (NIN/BVN + selfie liveness) and Paystack (dedicated virtual accounts, bank resolution, transfers, HMAC-SHA512 webhooks) behind clean Python `Protocol` interfaces so additional regions or providers can be added without touching the split engine or ledger.
- **Resend + `fpdf2` + Render:** Resend HTTP API delivers responsive HTML/text emails (`onboarding@resend.dev`), `fpdf2` generates lightweight PDF receipts/statements in-process, and `render.yaml` deploys the API, Celery worker, and Celery Beat cleanly.

---

## 9. Updating This Documentation

After editing `docs/paysplit-api-docs.md`, regenerate the PDF with:

```bash
python3 docs/build_pdf.py
```
