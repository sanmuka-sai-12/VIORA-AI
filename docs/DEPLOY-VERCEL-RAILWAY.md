# Deploying VIORA-AI on Vercel + Railway

This setup keeps VIORA's full FastAPI backend, Alembic migrations, Row-Level Security (RLS) enforcement, and `samesite="strict"` refresh-cookie security intact.

## Why Railway's default `DATABASE_URL` failed before

Two intentional security checks in VIORA block connecting directly with Railway's default Postgres URL:

1. **Driver scheme (`backend/viora/config.py`):** Railway provides `postgres://...` or `postgresql://...`, while VIORA requires `postgresql+psycopg://...`.
2. **Privileged owner role (`backend/viora/authorization/tenant.py`):** Railway's default `postgres` user is a superuser/table owner (`BYPASSRLS`). On startup, `require_application_role()` fails closed unless the app connects as an unprivileged, non-owner login role and migrations (`FORCE ROW LEVEL SECURITY`) are applied.

---

## Step 1 — Create Railway PostgreSQL & bootstrap roles

1. Create a new Railway project and add a **PostgreSQL** service (PostgreSQL 17).
2. In your Railway Postgres service **Variables / Connect**, copy the **public** connection URL (`DATABASE_PUBLIC_URL`, e.g. `postgresql://postgres:...@...proxy.rlwy.net:PORT/railway`).
3. Run the idempotent bootstrap script from your machine (repo root):

   ```powershell
   $env:RAILWAY_ADMIN_DATABASE_URL = "<paste DATABASE_PUBLIC_URL>"
   python scripts/bootstrap_railway_db.py --print-env
   ```

   This runs `alembic upgrade head`, creates unprivileged `viora_app` and `viora_verifier` roles using `grant_application_privileges()` and `grant_onboarding_verifier_privileges()`, verifies all RLS invariants, and prints the restricted URLs.

4. Save the printed `DATABASE_URL` and `AUTH_ONBOARDING_DATABASE_URL` safely, then clear the admin variable from your shell:

   ```powershell
   Remove-Item Env:RAILWAY_ADMIN_DATABASE_URL
   ```

---

## Step 2 — Deploy Backend on Railway

1. Connect this repository to a **new service** in the same Railway project.
   - Leave Root Directory at `/` (repository root) so [railway.json](../railway.json) builds [backend/Dockerfile](../backend/Dockerfile) with `alembic.ini` and `backend/` in context.
   - Railway health checks automatically target `/api/v1/health/ready`.
2. Attach a **Railway Volume** mounted at `/app/storage` so uploaded study PDFs/images survive redeploys.
3. Set these **Variables** on the Railway backend service:

   | Variable | Value |
   | :--- | :--- |
   | `APP_ENV` | `production` |
   | `DATABASE_URL` | Printed `postgresql+psycopg://viora_app:...@<internal-host>:5432/railway` |
   | `AUTH_ONBOARDING_DATABASE_URL` | Printed `postgresql+psycopg://viora_verifier:...@<internal-host>:5432/railway` |
   | `AUTH_SIGNING_KEY` | Random base64 secret (`python -c "import secrets,base64;print(base64.b64encode(secrets.token_bytes(32)).decode())"`) |
   | `AUTH_PROVIDER` | `local` (expo demo accounts) or `supabase` (live email invite flow) |
   | `AUTH_COOKIE_SECURE` | `true` |
   | `CORS_ORIGINS` | `https://<your-vercel-app>.vercel.app` (no trailing slash) |
   | `MEDIA_STORAGE_DIR` | `/app/storage` |
   | `AI_PROVIDER` | `cloudflare_worker` (or `openai`) + matching provider secret |
   | `ALLOW_LOCAL_AI_ENDPOINT` | `false` |

   *(For `DATABASE_URL` and `AUTH_ONBOARDING_DATABASE_URL`, replace the public proxy host:port with Railway's private host `postgres.railway.internal:5432` to avoid public egress latency/charges.)*

4. Generate a public domain for the Railway backend service (e.g. `viora-api-production.up.railway.app`).

---

## Step 3 — Deploy Frontend on Vercel

1. Update the placeholder domain in [web/vercel.json](../web/vercel.json) with your actual Railway backend domain:

   ```json
   {
     "rewrites": [
       {
         "source": "/api/:path*",
         "destination": "https://<your-railway-domain>.up.railway.app/api/:path*"
       },
       {
         "source": "/(.*)",
         "destination": "/index.html"
       }
     ]
   }
   ```

   This keeps `/api/*` requests same-origin with your Vercel URL so `samesite="strict"` refresh cookies work without weakening security, and serves `/login`, `/institution`, and `/auth/activate` on direct refresh.

2. Import the repository into **Vercel** with:
   - **Root Directory:** `web`
   - **Build Command:** `npm run build`
   - **Output Directory:** `dist`
   - **Leave `VITE_API_URL` unset** (so [client.ts](../web/src/api/client.ts) sends requests to relative `/api/v1/...`, hitting the Vercel rewrite).

3. Deploy, copy your `https://<your-vercel-app>.vercel.app` URL into Railway's `CORS_ORIGINS`, and verify:
   - `GET https://<your-vercel-app>.vercel.app/api/v1/health/ready` returns `{"status":"ready"}`.
   - Login, page refresh (refresh cookie rotation), and logout work in Chrome DevTools with zero `403` / `untrusted_origin` errors.

---

## Notes for Project Expo

- Keep your local `viora_demo` setup (`http://127.0.0.1:5174/`) ready as an offline backup if venue Wi-Fi drops.
- When `AUTH_PROVIDER=local`, seed your demo institution once against Railway Postgres using `bootstrap_institution` / an operator script (never commit passwords or `.env.*` files).

