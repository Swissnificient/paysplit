# PaySplit API

FastAPI backend for PaySplit's assessment. The API provides authentication and recovery, owner-scoped wallets and beneficiaries, signed Paystack collection-account/webhook flows, a balanced ledger, and outbox workers for automatic splits, transfers, and email.

## Run locally

1. Create and activate a virtual environment, then install dependencies:

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\Activate.ps1
   python -m pip install -r requirements.txt
   ```

2. Copy `.env.example` to `.env`. Set a random `JWT_SECRET_KEY` and generate a Fernet key for `BENEFICIARY_ENCRYPTION_KEY`:

   ```powershell
   Copy-Item .env.example .env
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
   ```

   Add your own Smile ID and Paystack sandbox credentials. In Smile ID, create a Sandbox API key and configure the public HTTPS callback URL in the partner dashboard. Set `SMILE_ID_PRIVACY_POLICY_URL` to the HTTPS privacy notice shown to users. Keep `ENABLE_TRANSFERS=false` until transfer testing is authorized. For password-reset email, configure SMTP settings and `PASSWORD_RESET_URL`. Never commit `.env`. Keep the encryption key stable; it protects beneficiary account numbers and queued reset-email bodies, and rotating it requires re-encryption.

3. Start the server and open the interactive API docs:

   ```powershell
   python -m alembic upgrade head
   uvicorn app.main:app --reload
   ```

   API docs: `http://127.0.0.1:8000/docs`; health check: `http://127.0.0.1:8000/health`.
   Import `postman_collection.json` into Postman for auth, wallet, and collection-account smoke tests.

The default database is local SQLite for quick setup. Set `DATABASE_URL` to a PostgreSQL connection string for deployment. Run `alembic upgrade head` to create the schema. `AUTO_CREATE_TABLES=true` is a development-only shortcut; keep it `false` in deployment and use migrations.

## Key flows and conventions

- Register at `POST /api/v1/auth/register`, log in at `POST /api/v1/auth/login`, and send the returned bearer token to protected routes.
- Access tokens are backed by revocable database sessions. `POST /api/v1/auth/logout` revokes the current session. Password recovery uses `POST /api/v1/auth/password-reset/request` and `POST /api/v1/auth/password-reset/confirm`; requests are non-enumerating and reset tokens are one-use, hashed in storage, and expire after 30 minutes.
- Create wallets, beneficiaries, and split rules under `/api/v1`. Beneficiary account numbers are encrypted at rest and only returned masked.
- KYC uses Smile ID Biometric KYC for Nigerian BVN/NIN checks, face matching, and liveness. `POST /api/v1/kyc/submit` requires the user's given and family names, an 11-digit ID, a JPEG selfie, 6-8 JPEG liveness frames, and explicit consent. The API returns `pending`; Smile ID posts the result to `POST /api/v1/kyc/webhook`, where the callback signature and timestamp are checked and the result is confirmed through Smile ID's status API before KYC is updated. Raw ID numbers and images are not persisted.
- Provision a Paystack dedicated collection account with `POST /api/v1/collection-accounts` using the account holder's first name, last name, and phone. `GET /api/v1/collection-accounts` returns the signed-in user's account; the account number is encrypted at rest. A repeated provision request returns the existing account instead of creating another.
- Paystack webhook intake at `POST /api/v1/webhooks/paystack` verifies `x-paystack-signature` and deduplicates provider references. Dedicated-account payments are mapped using Paystack's customer code; legacy checkout events may still use `metadata.user_id`.
- Unverified users are limited to ₦600,000 in gross successful pay-ins per Africa/Lagos calendar day. A pay-in that would exceed the cap is recorded but not split; a full refund is queued and its final status is tracked from Paystack refund events. Run `python -m app.workers.refunds` as a separate process (included in Compose).
- Refunds that time out, fail, or remain in `processing` are not blindly retried; inspect the Paystack dashboard and the payment status before taking action.
- `GET /api/v1/payments/{payment_id}/receipt` returns an owner-scoped JSON receipt with split allocations and refund status. `GET /api/v1/statements` returns recent activity (default 30 days), with optional timezone-aware `start`/`end` ISO-8601 bounds, `limit` (max 500), and `offset`.
- KYC, pay-in, split, refund, and terminal bank-transfer status changes enqueue deduplicated email notifications in the encrypted outbox. Configure SMTP and run `python -m app.workers.email`; messages are not delivered until a worker and SMTP credentials are available.
- Money is represented in integer kobo; percentage rule values are basis points (`1000` = `10%`). Percentage results round down to whole kobo. Unallocated remainder stays on the pay-in.
- Successful pay-ins and split allocations are posted as balanced, append-only ledger journals. Wallet balances are derived from ledger credits and debits; historical payments and splits are backfilled during migration.
- Execute a split with `POST /api/v1/splits/execute`, a successful pay-in ID, and a unique `Idempotency-Key`. Each pay-in can only be split once. Beneficiary allocations are blocked until KYC is verified.
- A successful pay-in with active split rules is queued for automatic processing. Run `python -m app.workers.splits` as a separate process. Split jobs and transfer jobs are database-backed outboxes; interrupted `processing` jobs require inspection rather than blind replay.
- Beneficiary allocations create queued transfer records. Run `python -m app.workers.transfers` only after configuring Paystack transfers. Transfers are disabled unless `ENABLE_TRANSFERS=true`; processing initiates real transfers from the Paystack balance. `GET /api/v1/transfers` shows status, and `POST /api/v1/transfers/{id}/reconcile` performs a read-only provider verification. Unknown transfer outcomes are not retried automatically. Historical beneficiary splits are marked `manual_review` and are never auto-disbursed.
- If Paystack requires OTP for a transfer, review its details and finalize it explicitly with `python -m scripts.finalize_transfer --transfer-id <id>`. The command prompts for the OTP without echoing it and also requires `ENABLE_TRANSFERS=true`; finalization can move money.
- Password reset messages are encrypted in the email outbox. Configure SMTP and run `python -m app.workers.email`; failed messages are recorded for inspection. Use the `email` Compose profile to start that worker.

Example requests:

```powershell
curl.exe -X POST http://127.0.0.1:8000/api/v1/auth/register `
  -H "Content-Type: application/json" `
  -d "{\"email\":\"demo@example.com\",\"password\":\"replace-with-a-long-password\"}"
curl.exe -X POST http://127.0.0.1:8000/api/v1/auth/login `
  -H "Content-Type: application/json" `
  -d "{\"email\":\"demo@example.com\",\"password\":\"replace-with-a-long-password\"}"
curl.exe http://127.0.0.1:8000/api/v1/auth/me -H "Authorization: Bearer <access-token>"
```

## Current assessment boundary

The collection-account, ledger, split/refund/transfer/email workers, and password recovery code are implemented and covered by local tests. Paystack test credentials passed a read-only `/balance` probe. Smile ID's sandbox endpoint is reachable, but its token endpoint rejected the configured credentials with HTTP 401, so Smile ID authentication is not yet verified. Neither check created a payment or KYC job. Smile ID KYC jobs, Paystack refunds/transfers, and SMTP have not been exercised live. Configure valid Smile ID sandbox credentials plus a public HTTPS callback and privacy-policy URL before submitting a KYC job, and use only provider-approved synthetic test identities. Verify refunds and transfers using Paystack test mode before using the workers with live credentials; never point them at a live key for a demo. Split executions use `planned` status: wallet allocations are credited internally, while beneficiary allocations remain payable until Paystack reports transfer success. If Paystack times out during account provisioning, refund submission, or transfer initiation, reconcile the provider state before taking further action.

## Docker Compose

1. Copy `.env.example` to `.env`, set a URL-safe `POSTGRES_PASSWORD`, and configure the application secrets.
2. Start the API, database, and automatic split worker:

   ```powershell
   docker compose up --build
   ```

3. Start the optional email worker once SMTP is configured:

   ```powershell
   docker compose --profile email up --build
   ```

The transfer worker is intentionally excluded from default startup. Enable `ENABLE_TRANSFERS=true` only with Paystack test credentials, then start it explicitly:

```powershell
docker compose --profile transfers up --build
```

Production deployments should run Alembic once before scaling API/worker replicas, require HTTPS for `PASSWORD_RESET_URL`, and store credentials in the host's secret manager.

## Free sandbox deployment

This is a low-cost assessment/demo setup, not a production recommendation:

- **API:** Render's free Python web service, configured by `render.yaml`. It sleeps after inactivity and can take about a minute to wake. Its filesystem is temporary, so do not use SQLite for hosted data.
- **Database:** Neon Free PostgreSQL. Create a project and copy its pooled connection string into Render as `DATABASE_URL`. Use the connection string form `postgresql+psycopg://...` with `sslmode=require`; the app also normalizes the standard `postgresql://` and `postgres://` prefixes. Neon Free may suspend compute while idle.
- **Privacy page:** GitHub Pages publishes `docs/` using `.github/workflows/deploy-pages.yml`. The site URL is `https://<github-user>.github.io/<repository>/privacy/`. A free GitHub Pages site requires a public repository.
- **Outbox processing:** `.github/workflows/process-outboxes.yml` runs split/refund workers on a five-minute schedule, and sends queued email only when SMTP secrets are configured. Configure repository Actions secrets `DATABASE_URL` and `PAYSTACK_SECRET_KEY`; the workflow refuses to call refunds unless the key starts with `sk_test_`. To enable email, also add `SMTP_HOST`, `SMTP_PORT`, `SMTP_USERNAME`, `SMTP_PASSWORD`, and `SMTP_FROM_EMAIL` (plus optional `SMTP_STARTTLS`/`SMTP_USE_SSL`). Public repositories receive free standard GitHub Actions usage. Scheduled workflows may be delayed or disabled by GitHub after extended repository inactivity.

### Setup order

1. Create a **public** GitHub repository and push the project. Confirm `.env` is not tracked; never publish credentials, real identity documents, or test-person data.
2. In the repository's **Settings → Pages**, select **GitHub Actions** as the build and deployment source. Review `docs/privacy/index.html` and confirm its controller/contact details. It states that Smile ID retention varies by product/agreement because a fixed period has not been confirmed. Wait for the “Deploy privacy policy” workflow to succeed and open the Pages URL.
3. Create a Neon Free project. In its SQL editor, create an application role/database if desired; copy the pooled connection string and keep `sslmode=require`.
4. In Render, create a Blueprint from the repository and select the free plan. When prompted, enter the Neon `DATABASE_URL`, `BENEFICIARY_ENCRYPTION_KEY`, Paystack **test** secret, Smile ID sandbox partner ID/API key, and the published `SMILE_ID_PRIVACY_POLICY_URL`. Generate the encryption key locally with `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"` and keep it stable.
5. After Render deploys, its external URL is the base of the webhook. The app builds `SMILE_ID_CALLBACK_URL` automatically as `<RENDER_EXTERNAL_URL>/api/v1/kyc/webhook`; confirm that exact URL is registered in the Smile ID sandbox dashboard. The service must be publicly reachable over HTTPS.
6. Add the same Neon connection string and Paystack **test** secret as repository **Settings → Secrets and variables → Actions** secrets named `DATABASE_URL` and `PAYSTACK_SECRET_KEY`. Configure the optional SMTP secrets if you want to test event emails. Run the outbox workflow manually once to verify it can connect. Keep `ENABLE_TRANSFERS=false`; these workflows do not enable bank transfers.
7. Check `https://<render-service>.onrender.com/health`, the deployed `/docs`, and the Pages privacy URL. Configure the exact callback URL in Smile ID and run sandbox tests with only synthetic test data. Do not submit real identities until the Smile ID agreement and retention details have been reviewed.

Render's free web service can sleep, free resources have quotas, and Neon/GitHub may impose their current free-tier limits. Refund and split workflows are best-effort scheduled processing, not an always-on production queue. Never use this configuration for real identity data or live-money processing.

## Tests

```powershell
pytest -q
```

Tests use isolated SQLite databases and mocked provider requests; they do not call Smile ID, Paystack, or SMTP.

Run the local assessment demo after applying migrations and configuring a Paystack **test** secret:

```powershell
python scripts/demo.py
```

The demo signs a synthetic local pay-in webhook and runs one automatic split; it does not call Paystack or initiate a bank transfer.

Recorded walkthrough: [PaySplit submission demo](docs/demo/paysplit-submission-demo.webm). It shows a local synthetic user registration, signed test webhook, automatic split, receipt, statement, and wallet balance verification. It does not call external providers or move real money.

Regenerate the checked-in OpenAPI schema after changing routes:

```powershell
python scripts/export_openapi.py
```

## Tool choices

- **Python and FastAPI:** quick, typed REST API delivery with generated OpenAPI docs at `/openapi.json`.
- **SQLAlchemy and PostgreSQL:** explicit ownership-scoped persistence with PostgreSQL as the intended production system of record; SQLite keeps local setup simple.
- **Argon2 and JWT:** password hashing and revocable database-backed bearer sessions without storing plaintext credentials.
- **Smile ID and Paystack:** selected Nigerian identity/payment sandboxes; HTTPX adapters keep provider calls server-side and require real sandbox credentials.
- **pytest:** isolated API and monetary-allocation tests. Tests stub Smile ID and use a signed local Paystack event; they do not claim a live sandbox run.
