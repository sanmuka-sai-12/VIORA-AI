# AUTH-1 — Managed Authentication Feasibility & Integration Design (Supabase Auth)

- **Branch:** `auth/integration` (branched from `main` at `5238ff2`)
- **Status:** Architectural proposal — **awaiting approval** (no production code, schema, or database changes applied)
- **Scope:** Feasibility assessment, target architecture, security & free-tier trade-offs, local development strategy, migration/rollback plan, and phased implementation roadmap for integrating **Supabase Auth** while preserving VIORA-AI's internal identities, PostgreSQL database, forced RLS, H2 invitation consent, and immediate authorization revocation.

---

## 1. Executive Summary & Feasibility Verdict

Integrating **Supabase Auth** as VIORA-AI's managed authentication and email-verification provider is **feasible and recommended**, provided it is integrated **only as an external identity & credential provider** behind a Backend-for-Frontend (BFF) / JWKS boundary—**not** by migrating VIORA-AI's application database or authorization model to Supabase.

Key architectural decisions:
1. **Preserve Internal `users.user_id`:** Domain tables (`memberships`, `role_grants`, `teacher_assignments`, `student_enrolments`, `official_assessments`, `personal_learning_sessions`, etc.) continue to reference `users.user_id` (`ON DELETE RESTRICT`). An `external_identities` mapping table binds `(provider='supabase', external_subject)` to `users.user_id`.
2. **Preserve PostgreSQL + Forced RLS + Immediate Revocation:** VIORA-AI continues to run its own PostgreSQL 17 database with `viora_app` non-owner DML privileges and forced RLS. `AuthorizationService.transaction()` continues to re-read `users.status`, `memberships`, `role_grants`, `teacher_assignments`, `student_enrolments`, and `institutions.active` on every request and before sensitive mutations (`recheck()`), guaranteeing **immediate authorization revocation** regardless of JWT TTL.
3. **Preserve Zero-Token-Storage Security (BFF Cookie Pattern):** Do **not** use `supabase-js`'s default `localStorage` session persistence in the React SPA. Instead, keep access tokens in memory only and retain FastAPI's `__Host-viora-refresh` `HttpOnly` cookie + `Origin` + `X-Viora-CSRF: 1` boundary (or broker Supabase refresh tokens server-side in `auth_sessions`).
4. **Custom SMTP is Mandatory:** Supabase's Free-tier built-in mailer is capped at **2 emails/hour**, restricted to **project organization team members only**, and blocks custom email templates. A custom SMTP provider (e.g., Resend, Postmark, Amazon SES) is required for any real onboarding or password recovery.
5. **Disable Public Signups:** Public self-registration (`Allow new users to sign up`) must be disabled for Email and all OAuth providers so onboarding remains strictly institution-controlled.

---

## 2. Existing System Baseline (`5238ff2`)

| Layer | Current Implementation | Invariants to Preserve |
| :--- | :--- | :--- |
| **Identity** (`backend/viora/identity/models.py`) | `users` (`user_id`, `display_name`, `status`), `verified_identity_attributes` (`email`/`phone`, `UNIQUE (kind, normalized_value)`), `password_credentials` (`Argon2id` via `pwdlib`). | `user_id` is the canonical PK across 36+ tenant tables; `viora_app` has `SELECT`-only on `verified_identity_attributes`. |
| **Sessions** (`backend/viora/identity/auth.py`, `router.py`) | Short-lived HS256 JWTs (`sub`, `sid`, `iss`, `aud`, `iat`, `exp`) in JS memory; 32-byte opaque refresh tokens stored as SHA-256 hashes in `refresh_tokens` under `auth_sessions` family root with replay revocation; `__Host-viora-refresh` `HttpOnly` cookie + `Origin` + `X-Viora-CSRF: 1`. | Zero tokens in `localStorage`/`sessionStorage`; refresh replay revokes entire session family; `logout_all` and password change revoke all sessions. |
| **H2 Onboarding & Consent** (`account_invitations`, `verify_invitation.py`) | `POST /tenants/{id}/memberships/onboard` creates `MembershipRecord(status='invited', consent_required=True)` and `AccountInvitation(purpose='activation'|'membership')`. New accounts require out-of-band operator email verification (`verify_invitation.py` CLI) before activation; existing accounts require authenticated consent (`accept_membership_invite`). | Invite token possession never overwrites an existing account's password; existing accounts must explicitly consent while signed in; unverified claims never enter `verified_identity_attributes`. |
| **Authorization & RLS** (`backend/viora/authorization/public.py`) | `AuthorizationService.transaction()` verifies bearer token, validates `users.status` and `auth_sessions`, binds `viora.tenant_id` & `viora.actor_id` in `READ COMMITTED`, evaluates `Policy`, and supports `recheck()` before state changes. | Immediate revocation on role/membership/assignment/institution/account changes; fail-closed RLS on all tenant tables + `security_events` + `account_invitations`. |
| **Frontend** (`web/src/auth/session.ts`) | `AuthController` holds access token in closure memory, coalesces concurrent refreshes via `RefreshCoordinator`, clears state on ambiguous refresh/logout. | No `localStorage`/`sessionStorage` tokens; automatic CSRF header and cookie credentials on auth endpoints. |

---

## 3. Target Integration Architecture

```text
+-------------------+        HTTPS (Memory JWT + HttpOnly Cookie)        +------------------------+
|   React SPA       | <------------------------------------------------> |   FastAPI Backend      |
|  (AuthController) |   POST /api/v1/auth/* (Origin + X-Viora-CSRF: 1)   |  (Auth Broker + API)   |
+-------------------+                                                    +-----------+------------+
                                                                                     |
                       +-------------------------------------------------------------+-----------------------------+
                       |                                                                                           |
                       v                                                                                           v
+----------------------------------------------+                                      +---------------------------------------+
|  Supabase Auth (GoTrue)                      |                                      |  VIORA-AI PostgreSQL 17 (Forced RLS)  |
|  - Email/Password & Recovery                 |                                      |  - users (canonical user_id)          |
|  - Invite-only (Signups OFF)                 |                                      |  - external_identities (sub->user_id) |
|  - Asymmetric JWTs (ES256 / RS256)           |                                      |  - auth_sessions / memberships /      |
|  - JWKS: /auth/v1/.well-known/jwks.json      |                                      |    role_grants / account_invitations  |
|  - Custom SMTP (Resend / SES / Postmark)     |                                      |  - All 36+ tenant tables              |
+----------------------------------------------+                                      +---------------------------------------+
```

### 3.1 FastAPI JWT / JWKS Validation
- **Asymmetric Signing Keys (`ES256` / `RS256`):** Configure Supabase Auth to use asymmetric JWT signing keys instead of the legacy shared `HS256` secret. FastAPI never needs to hold or distribute a symmetric signing secret.
- **JWKS Verification:** FastAPI's `Authentication` adapter fetches and caches public keys from `https://<project-ref>.supabase.co/auth/v1/.well-known/jwks.json` using `jwt.PyJWKClient(..., cache_keys=True)` (with bounded cache TTL and key-rotation fallback on unknown `kid`).
- **Strict Claim Enforcement:**
  - Pin `algorithms=["ES256", "RS256"]` (reject `HS256` and `none`).
  - Require `["sub", "iss", "aud", "iat", "exp"]`, validate `iss == "https://<project-ref>.supabase.co/auth/v1"` and `aud == "authenticated"` (`strict_aud=True`).
  - Bound token size (`<= MAX_ACCESS_TOKEN_LENGTH`).
  - Map `sub` (Supabase UUID) → internal `users.user_id` via `external_identities` (and verify `users.status == AccountStatus.active` + `auth_sessions` unrevoked).

### 3.2 React & Secure Session Management (BFF vs Direct `supabase-js`)
- **Evaluated Options:**
  1. *Direct `supabase-js` in React (`localStorage`):* Violates VIORA-AI's zero-Web-Storage security invariant (XSS token exfiltration risk) and loses server-side refresh replay detection. **Rejected.**
  2. *BFF Auth-Proxy in FastAPI (Recommended):* FastAPI exposes the existing `/api/v1/auth/login`, `/refresh`, `/logout`, `/logout-all`, and recovery/invite endpoints. FastAPI authenticates against Supabase Auth (or exchanges PKCE/OTP verification codes), stores/rotates refresh state server-side in `auth_sessions` (with an encrypted/hashed server-side binding), and returns short-lived access tokens to React memory + `__Host-viora-refresh` `HttpOnly` cookie.
- **Benefits:** Preserves `web/src/auth/session.ts` contracts, `acceptance.mjs` zero-storage assertions, `Origin` + `X-Viora-CSRF: 1` protections, and immediate session-family revocation.

### 3.3 Verified Identity Mapping (`external_identities`)
- Add a dedicated mapping table (managed by schema-owner migrations, `SELECT`-only or tightly scoped for `viora_app`):
  ```sql
  CREATE TABLE external_identities (
      provider TEXT NOT NULL,           -- e.g. 'supabase'
      external_subject TEXT NOT NULL,   -- Supabase auth.users.id (UUID string)
      user_id UUID NOT NULL REFERENCES users(user_id) ON DELETE RESTRICT,
      verified_email TEXT NOT NULL,
      created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
      updated_at TIMESTAMPTZ NOT NULL DEFAULT now(),
      PRIMARY KEY (provider, external_subject),
      UNIQUE (provider, user_id)
  );
  ```
- **Strict Linking Rules:**
  - Only link an `external_subject` to an existing `user_id` when Supabase reports the email as verified (`email_verified == true` / `email_confirmed_at IS NOT NULL`) and it matches the normalized email in `verified_identity_attributes` or a pending `AccountInvitation.invited_email` for `purpose='activation'`.
  - Unverified external claims must never be linked to an existing `user_id` or written to `verified_identity_attributes`.

### 3.4 Institution-Controlled Onboarding & H2 Consent Preservation
- **Public Signups Disabled:** In Supabase Dashboard → Authentication → Providers → Email (and all OAuth providers), set **Allow new users to sign up = OFF**.
- **New Account Onboarding (`purpose='activation'`):**
  1. Institution admin calls `POST /tenants/{tenant_id}/memberships/onboard` (same API contract).
  2. FastAPI creates `User(status=active)` (or `pending` until activation), `MembershipRecord(status='invited', consent_required=True)`, and `AccountInvitation(purpose='activation', invited_email=...)`.
  3. FastAPI (using `SUPABASE_SERVICE_ROLE_KEY`, strictly backend-only) calls `supabase.auth.admin.generateLink({ type: 'invite', email })` or `inviteUserByEmail(email)` so Supabase dispatches a single-use verification link via **Custom SMTP**.
  4. Clicking the link verifies mailbox ownership (replacing the manual `verify_invitation.py` operator CLI in production), allows the user to set their initial password via `updateUser` / FastAPI broker, records `VerifiedIdentityAttribute`, creates `external_identities`, and activates **only** that pending membership (`consent_required=False`).
- **Existing Account Onboarding (`purpose='membership'`):**
  - If the email already exists in `verified_identity_attributes`, FastAPI does **not** call `inviteUserByEmail` and does **not** touch Supabase credentials. It issues the H2 `AccountInvitation(purpose='membership')`; the user must sign in as that account and explicitly call `accept_membership_invite` to consent.

### 3.5 Password Recovery & Custom SMTP
- **Recovery Flow:** User submits email → FastAPI forwards to Supabase `/auth/v1/recover` (with IP/user rate-limiting) → Supabase sends recovery email via Custom SMTP → user completes PKCE/OTP verification and sets new password → FastAPI revokes all `auth_sessions` for that `user_id` and calls `supabase.auth.admin.signOut(..., scope="global")`.
- **Custom SMTP:** Configure Resend, Postmark, or Amazon SES in Supabase Auth SMTP settings and customize the **Invite User** and **Reset Password** templates to route to VIORA-AI's frontend callback URL (`/auth/callback` / `/#invite=...`).

### 3.6 Immediate Authorization Revocation
- Supabase JWTs are stateless until `exp` (default 1 hour; configurable down to 5–15 minutes).
- VIORA-AI **does not rely on JWT expiry for authorization revocation**:
  - `AuthorizationService.transaction()` executes inside `READ COMMITTED` and queries `users.status`, `institutions.active`, `memberships.status`, `role_grants.revoked_at`, `teacher_assignments.active`, and `student_enrolments.active` on **every request**, plus `recheck()` before state-changing mutations.
  - Additionally, disabling a user (`users.status = 'disabled'`) or revoking all sessions updates `auth_sessions.revoked_at` and optionally calls Supabase Admin `updateUserById(external_subject, { ban_duration: ... })` / `signOut(..., scope="global")`.

---

## 4. Free-Tier Restrictions, Rate Limits & Security Trade-Offs

| Dimension | Supabase Free Tier Behavior | Impact on VIORA-AI & Mitigation |
| :--- | :--- | :--- |
| **MAU Quota** | **50,000 Monthly Active Users** (unique users who sign in or refresh in a calendar month). | Sufficient for initial college pilots; monitor MAU usage in Supabase dashboard before scaling. |
| **Built-in Emailer** | **2 emails/hour**, **org team members only**, templates locked. | **Blocker without Custom SMTP.** Mitigated by configuring Custom SMTP (Resend/SES/Postmark), which lifts org restriction, unlocks templates, and raises baseline to 30 emails/hr (adjustable). |
| **Endpoint Rate Limits** | **30 requests / 5 min per IP** on signup/recover/magiclink; **60s per-user cooldown** on OTP/recovery. | Acceptable for normal usage; campus NAT/shared Wi-Fi IPs could hit 30/5min during simultaneous onboarding—mitigate via staggered batch onboarding or rate-limit adjustment with Custom SMTP. |
| **Project Pausing** | Free-tier projects pause after **7 days of inactivity**. | **Operational risk** for low-traffic periods; upgrade to Supabase Pro before production launch, and retain `AUTH_PROVIDER=local` fallback. |
| **Availability / Vendor Coupling** | Outages in Supabase Auth block new logins and refreshes. | Existing in-flight sessions with valid local `auth_sessions` + cached JWKS continue cleanly until expiry; BFF abstraction allows emergency fallback. |
| **Service Role Key** | `SUPABASE_SERVICE_ROLE_KEY` bypasses all Supabase Auth/RLS restrictions. | Never expose to Vite/React (`VITE_*`); store only in backend secrets manager and restrict to admin onboarding/migration/revocation paths. |

---

## 5. Local Development & CI Strategy

- **No Cloud Dependency for Tests/CI:**
  - Keep `AuthProvider` behind VIORA-AI's `Authentication` port (`AUTH_PROVIDER=local` default in dev/CI).
  - Unit tests, PostgreSQL RLS integration tests (`pytest -m postgres`), and Playwright E2E acceptance (`web/e2e/acceptance.mjs`) continue to run offline against `AUTH_PROVIDER=local` without needing live Supabase cloud credentials.
- **Local Supabase Testing (`AUTH_PROVIDER=supabase`):**
  - Developers can run `supabase start` (Supabase CLI) to spin up local GoTrue (`http://127.0.0.1:54321`) and **Mailpit** (`http://127.0.0.1:54324`) to inspect invite and recovery emails completely offline.
  - JWKS validation tests in `pytest` use local ephemeral RSA/EC keys and mock/local JWKS payloads—never live network calls in CI.

---

## 6. Migration Strategy & Rollback Plan

### 6.1 Migration Strategy (Zero Forced Password Resets)
1. **Schema Preparation (Forward-Only Migration):** Add `external_identities` table with RLS/grants (`viora_app` `SELECT, INSERT, UPDATE`, no `DELETE`).
2. **User & Hash Import:** Export existing active users from `users` + `verified_identity_attributes` + `password_credentials` (`Argon2id` hashes) and import into Supabase via `supabase.auth.admin.createUser({ email, password_hash, email_confirm: true })`. Record `(provider='supabase', external_subject=sb_user.id, user_id=viora_user.user_id)` in `external_identities`.
3. **Dual-Mode Cutover (`AUTH_PROVIDER=hybrid` → `supabase`):**
   - During `hybrid` window, FastAPI accepts both legacy HS256 JWTs and Supabase ES256/RS256 JWKS JWTs, while new logins route through Supabase Auth.
   - Once all active `auth_sessions` expire or rotate, switch `AUTH_PROVIDER=supabase`.

### 6.2 Rollback Plan
- **Instant Config Rollback:** Because `users.user_id`, `verified_identity_attributes`, `password_credentials`, `memberships`, `role_grants`, and all RLS policies remain intact in VIORA-AI's PostgreSQL database, switching `AUTH_PROVIDER=local` and restarting FastAPI immediately restores self-hosted authentication with **zero data loss** and **zero schema rollback**.
- Users who changed passwords via Supabase during the `hybrid`/`supabase` window can either reset via `verify_invitation.py` / recovery or have their hashes synced if needed.

---

## 7. Phased Implementation Plan (Awaiting Approval)

| Phase | Scope | Key Deliverables & Exit Criteria |
| :--- | :--- | :--- |
| **Phase 1: Identity Mapping & JWKS Verifier** | Schema + Backend Auth Adapter | Forward migration for `external_identities`; `SupabaseJwtVerifier` (`PyJWKClient` + ES256/RS256 + strict claims); `AUTH_PROVIDER=local\|hybrid\|supabase` config; unit & mocked-JWKS tests. |
| **Phase 2: Custom SMTP & Invite-Only Onboarding** | Supabase Project Config + H2 Integration | Configure Custom SMTP & disable public signups; integrate `inviteUserByEmail` / `generateLink` for `purpose='activation'` while preserving `accept_membership_invite` consent for existing accounts. |
| **Phase 3: BFF Session & Password Recovery** | FastAPI Auth Router + React | Wire `/api/v1/auth/login`, `/refresh`, `/logout`, and password recovery through FastAPI BFF preserving `__Host-viora-refresh` cookie, memory-only tokens, and `auth_sessions` revocation. |
| **Phase 4: User Migration, E2E & Rollback Drill** | Cutover & Verification | Import `Argon2id` hashes via `createUser` into staging Supabase; run full Playwright E2E (with local Mailpit); execute `AUTH_PROVIDER=local` rollback drill before production cutover. |
