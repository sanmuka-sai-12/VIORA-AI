# AUTH-2A — Authentication provider foundation

## Approved scope and implementation plan (2026-12-02)

The AUTH-1 proposal is preserved in checkpoint `fb0ef73`, based on `5238ff2`.
The user authorized AUTH-2A only; later AUTH-1 phases remain unapproved.

Policy: planning=deep; context_depth=dependency; verification_depth=impact;
delegation=one-read-only-security-review; reasons=authentication-boundary, forward-migration, restricted-role.
Allowed writes: identity provider/service/models, database grants, migration 0026,
focused backend regressions, and this integration record in VIORA-AI-auth.

Design: a typed credential-provider port resolves a previously provisioned internal
user ID. Local credentials remain the default. A test-injected external adapter
accepts only a trusted verifier's exact provider, issuer and opaque subject tuple.
It performs a read-only mapping lookup, never an email match or account creation.
AuthService retains user locking, active-account checks, local token issuance,
refresh replay detection, immediate session revocation and H2 consent.

Alternatives: direct external bearer authorization would bypass local session
revocation; hybrid credential fallback could revive obsolete credentials. Neither
is part of AUTH-2A. No provider selector, hosted integration or linking API is added.
External password changes and activation are explicitly unsupported in this phase.

- [x] Preserve and checkpoint the original AUTH-1 proposal.
- [x] Add failing mocked-provider/PostgreSQL security regressions.
- [x] Implement providers.py, AuthService delegation, ExternalIdentityMapping model,
  forward migration 0026 and SELECT-only application grants.
- [x] Verify collisions, unknown identities, unauthorized writes, account disable,
  issuer isolation, tenant isolation, H2 consent and immediate revocation using a
  disposable PostgreSQL 17 instance; run affected and backend regression checks.
- [x] Record evidence in the separate AUTH-2A implementation commit; stop at this phase.

## Security corrections (supersede the historical proposal below)

1. A verified external email, matching internal email, or invitation possession
   never authorizes account linking. Mapping creation requires a separate trusted
   operator workflow with independent proof of both identities and explicit
   approval; no such workflow is exposed by AUTH-2A. Test fixtures seed mappings
   with schema-owner credentials only. Runtime roles receive SELECT only.
2. Identity keys include provider AND exact trusted issuer AND opaque external
   subject; no email or tenant claims determine identity. A unique constraint also
   limits each internal user to one subject per provider/issuer. Foreign keys
   reference existing users with ON DELETE RESTRICT. No membership is granted by
   a mapping. Identity mappings are global authentication data, not tenant grants.
3. No automatic credential fallback, hybrid mode, or unconditional rollback.
   External password changes make old local credentials potentially stale. Any
   future cutback requires explicit credential-authority reconciliation or secure
   recovery, revocation of existing sessions, and a reviewed operational plan.
   Existing local password changes remain atomic with local session revocation.
4. No hosted Supabase provisioning, credential migration, SMTP, frontend changes,
   live inference, network verifier or external-token acceptance in this phase.
5. Historical vendor limits and proposed SDK calls below are unverified AUTH-1
   research, not implementation commitments or operational instructions.

---

## Historical AUTH-1 proposal (superseded where corrected above)

# AUTH-1 — Managed Authentication Feasibility & Integration Design (Supabase Auth)

- **Branch:** `auth/integration` (branched from `main` at `5238ff2`)
- **Status:** Architectural proposal — **awaiting approval** (no production code, schema, or database changes applied)
- **Scope:** Feasibility assessment, target architecture, security & free-tier trade-offs, local development strategy, migration/rollback plan, and phased implementation roadmap for integrating **Supabase Auth** while preserving VIORA-AI's internal identities, PostgreSQL database, forced RLS, H2 invitation consent, and immediate authorization revocation.

---

## 1. Executive Summary & Feasibility Verdict

Integrating **Supabase Auth** as VIORA-AI's managed authentication and email-verification provider is **feasible and recommended**, provided it is integrated **only as an external identity & credential provider** behind a Backend-for-Frontend (BFF) / JWKS boundary—**not** by migrating VIORA-AI's application database or authorization model to Supabase.

Key architectural decisions:
1. **Preserve Internal `users.user_id`:** Domain tables (`memberships`, `role_grants`, `teacher_assignments`, `student_enrolments`, `official_assessments`, `personal_learning_sessions`, etc.) continue to reference `users.user_id` (`ON DELETE RESTRICT`). An `external_identities` mapping table binds `(provider, issuer, external_subject)` to `users.user_id`.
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

### 3.3 External Identity Mapping (corrected for AUTH-2A)
- Migration `0026_external_identities` adds `(provider, issuer, external_subject)`
  as the primary key and `UNIQUE (provider, issuer, user_id)`, with an existing-user
  foreign key (`ON DELETE RESTRICT`) and `created_at` timestamp.
- Keys are exact, case-sensitive values. Provider and issuer are pinned by trusted
  server composition, never selected by a client. Subjects are opaque, not emails.
- Runtime roles have SELECT only; the migration removes inherited table grants,
  including PUBLIC access, and grants SELECT to existing identity-reader roles.
  New installations receive the same restriction from application-role provisioning.
- No automatic linking or linking API exists. Neither verified-email equality nor
  invitation possession proves authority to bind an existing internal account.
  Privileged mapping provisioning requires independent proof and explicit approval.
- This is global pre-login authentication data, like verified identity attributes;
  tenant authorization remains in forced-RLS memberships and domain tables.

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
| **Project Pausing** | Free-tier projects pause after **7 days of inactivity**. | **Operational risk** for low-traffic periods; upgrade to Supabase Pro before production launch, and define explicit provider-outage handling; never fall back to local credentials automatically. |
| **Availability / Vendor Coupling** | Outages in Supabase Auth block new logins and refreshes. | Existing in-flight sessions with valid local `auth_sessions` + cached JWKS continue cleanly until expiry; provider failures fail closed; any credential-authority cutback needs a reviewed recovery plan. |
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

## 6. Migration Strategy & Credential Authority (corrected)

AUTH-2A applies additive migration 0026 only. Existing user IDs, password hashes,
verified identifiers, memberships, consent and sessions are not rewritten or
imported. Runtime roles cannot create, update, delete or truncate identity mappings.
Schema downgrade is allowed only for an empty mapping table; existing bindings
require a reviewed forward migration. This schema-only development round trip does
not authorize credential fallback or operational rollback after password changes.

Credential migration and hybrid authentication are deferred. There is no automatic
fallback. After any future external password change, the old local hash is not a
valid rollback source. Cutback requires a deliberate credential-authority decision,
secure recovery/re-enrollment as needed, and revocation of existing sessions. The
invitation verification CLI is not an existing-account password-reset mechanism.

## 7. Historical Phases (not authorized by AUTH-2A)

| Phase | Scope | Key Deliverables & Exit Criteria |
| :--- | :--- | :--- |
| **Phase 1: Identity Mapping & JWKS Verifier** | Schema + Backend Auth Adapter | Forward migration for `external_identities`; `SupabaseJwtVerifier` (`PyJWKClient` + ES256/RS256 + strict claims); explicit provider configuration after credential-authority review; unit & mocked-JWKS tests. |
| **Phase 2: Custom SMTP & Invite-Only Onboarding** | Supabase Project Config + H2 Integration | Configure Custom SMTP & disable public signups; integrate `inviteUserByEmail` / `generateLink` for `purpose='activation'` while preserving `accept_membership_invite` consent for existing accounts. |
| **Phase 3: BFF Session & Password Recovery** | FastAPI Auth Router + React | Wire `/api/v1/auth/login`, `/refresh`, `/logout`, and password recovery through FastAPI BFF preserving `__Host-viora-refresh` cookie, memory-only tokens, and `auth_sessions` revocation. |
| **Phase 4: User Migration, E2E & Rollback Drill** | Cutover & Verification | Import `Argon2id` hashes via `createUser` into staging Supabase; run full Playwright E2E (with local Mailpit); test a reviewed credential recovery/cutback plan before production cutover. |


## AUTH-2A verification ledger

- Initial red: injecting a rejecting provider raised an unexpected-keyword error;
  local login succeeded beforehand, proving the regression exercised the new port.
- Focused provider suite: 22 passed on disposable PostgreSQL 17.12. Real schema-owner
  and restricted runtime roles; only external credential verification is mocked.
- Combined auth/H2/authorization suite: 66 passed before the three additional
  opaque-subject/consent cases; all added cases passed in the 22-test provider run.
- Full backend first run: 292 passed, 4 failed. Fixed the stale migration-head
  assertion, explicitly initialized the provider in the manually constructed H2
  test service, and allowed empty-table schema downgrades needed by two existing
  migration round-trip tests. A populated mapping downgrade fails atomically.
- Post-fix provider/H2/migration regressions: 32 passed.
- Ruff and changed-file formatting pass. OpenAPI regeneration has no diff.
  Online Alembic metadata check reports no new upgrade operations; offline upgrade
  SQL generation passes. Independent read-only security review found no remaining
  actionable findings, including after the guarded-downgrade change.
- Runtime used: Python 3.12 (installed dependencies), PostgreSQL 17.12. The repository
  recommends Python 3.13.16; that interpreter lacks the project dependencies here.
- Structural note: provider extraction deliberately retains AuthService as the
  session/consent owner. Local password mutation is gated to LocalAuthProvider;
  future managed credential mutation needs its own explicit authority boundary.
  Identity-key size limits are named and account for UTF-8 composite-index bounds.
- No hosted services, credential imports, SMTP, frontend changes or live inference.

Final full backend run: `python -m pytest -q` -> **299 passed, 29 warnings** in
301.08 seconds, exit 0. Warnings are deprecations for existing `initial_password`
usage in onboarding tests and membership_router.py. All four first-run failures
are resolved. Fresh Ruff, Alembic check and diff-whitespace checks pass.

AUTH-2A is committed separately from the preserved AUTH-1 checkpoint. The disposable
container `viora-auth2a-postgres` is removed after verification; the existing
application database/container is untouched. No push, merge or deployment.

VERDICT: PASS

---

## AUTH-2B — Supabase authentication adapter

- Implemented `SupabaseAuthSettings` and explicit `AuthSettings.provider` (`"local"` | `"supabase"`) configuration in `backend/viora/config.py`, requiring HTTPS in production and rejecting mismatched or incomplete provider settings.
- Implemented `BoundedJwksCache`, `SupabaseJwtVerifier`, `SupabaseIdentityVerifier`, and `build_supabase_provider` in `backend/viora/identity/supabase.py`:
  - Credential verification via Supabase `/auth/v1/token?grant_type=password` with `follow_redirects=False`, bounded response size, and fail-closed `AuthProviderUnavailable` on provider outages (mapped to HTTP `503 auth_unavailable` in `backend/viora/identity/router.py` without credential/token leakage).
  - Strict asymmetric JWT validation (`ES256`/`RS256` only, `kid` required, `iss`/`aud`/`sub`/`iat`/`exp` enforced with `strict_aud=True`).
  - Thread-safe, TTL- and key-count-bounded JWKS caching with cooldown-guarded key rotation.
- Wired `build_auth_service` in `backend/viora/identity/public.py` to compose `ExternalAuthProvider` when `provider == "supabase"`, preserving VIORA-issued sessions, `external_identities` mappings, immediate revocation, tenant isolation, and H2 consent with no automatic credential fallback.
- Verification:
  - `ruff check` and `ruff format` pass on all changed files.
  - Mocked HTTP/JWKS regressions (`test_supabase_adapter.py`) and disposable PostgreSQL 17.12 workflow tests (`test_supabase_auth_postgres.py`) passed (`11 passed in 17.52s`); combined affected auth/H2/provider suite (`test_supabase_adapter.py`, `test_supabase_auth_postgres.py`, `test_auth_providers_postgres.py`, `test_h2_identity_security_postgres.py`, `test_h2_identity_security.py`) passed (`44 passed in 44.61s`).
  - Disposable container `viora-auth2b-postgres` removed after verification; no hosted provisioning, credential migration, SMTP, or frontend changes.

---

## AUTH-3A — Real Supabase Integration

- **Configuration & key-boundary hardening:**
  - Verified persistent `.env` remains `AUTH_PROVIDER=local`; Supabase was enabled only in-process during isolated verification.
  - Verified `sb_publishable_` key compatibility with the adapter's `apikey` header against the hosted Supabase `/auth/v1/token?grant_type=password` and `/.well-known/jwks.json` (`1` `EC` / `ES256` key) endpoints.
  - Hardened `SupabaseAuthSettings.validate_supabase` in `backend/viora/config.py` to reject privileged `sb_secret_` keys in `AUTH_SUPABASE_ANON_KEY`, with regression coverage in `backend/tests/test_supabase_adapter.py`.
- **Clock-skew fix discovered during live verification:**
  - Live Supabase JWTs exhibited ~0.15s `iat` lead relative to local system time, causing PyJWT `ImmatureSignatureError` at `leeway=0`. Added bounded `JWT_CLOCK_SKEW_LEEWAY_SECONDS = 5` in `backend/viora/identity/supabase.py` (with unit tests for `+2s` accepted and `+60s` rejected).
- **Live end-to-end verification (disposable `viora-auth3a-postgres` at `0026_external_identities`, synthetic test user):**
  - Unmapped real Supabase identity rejected (`AuthFailure`) even with matching `verified_identity_attributes` email.
  - Explicit `external_identities` mapping (`provider='supabase'`, exact `issuer`, `external_subject`) enabled real managed login, VIORA `TokenPair` / `AuthSession` issuance, `AuthorizationService.transaction()` tenant isolation (own tenant allowed, foreign tenant `403`), refresh rotation + replay revocation, and `logout_all` immediate revocation (`401`).
- **Focused regressions & cleanup:**
  - `ruff check` passed on `viora/config.py`, `viora/identity/supabase.py`, and `tests/test_supabase_adapter.py`.
  - `pytest tests/test_supabase_adapter.py` passed (`6 passed in 2.12s` after final test edit); combined PostgreSQL auth/H2/provider tests in `test_supabase_auth_postgres.py`, `test_auth_providers_postgres.py`, `test_h2_identity_security_postgres.py`, and `test_h2_identity_security.py` passed (`38/38` in the 44-test run).
  - Temporary `AUTH3A_TEST_*` credentials removed from `.env`; temporary sessions/mappings/roles and disposable container `viora-auth3a-postgres` removed. Original `viora-ai-db-1` untouched; no credential migration, SMTP, or frontend changes.
- **Before AUTH-3B (blockers / prerequisites):**
  - Custom SMTP (Resend/SES/Postmark) is still unconfigured (free-tier built-in mailer is restricted to org members / 2 emails/hr).
  - Operator-controlled `external_identities` provisioning / onboarding workflow and BFF/frontend auth flow remain deferred to later phases.
  - Recommend deleting or disabling the synthetic test user in Supabase Dashboard if no longer needed for manual testing.

---

## AUTH-3B.2 — Secure Managed Institutional Onboarding

- **Database schema, RLS & privilege boundary (`0027_managed_onboarding`):**
  - Extended `account_invitations` with lifecycle status (`pending`, `provisioning`, `awaiting_activation`, `accepted`, `expired`, `revoked`, `failed`, `provisioning_indeterminate`), backfill for `0025`/`0026` rows, and partial unique indexes (`uq_account_invitations_active_tenant_email`, `uq_account_invitations_external_user`).
  - Added `managed_invitation_provisions` (with `FORCE ROW LEVEL SECURITY` and `REVOKE ALL` from `viora_app`/`PUBLIC`) plus `managed_activation_sessions` (Fernet-encrypted transient activation session store with `password_attempted_at` crash-recovery tracking and bounded expiration cleanup).
  - Enforced least-privilege split via dedicated `viora_hosted_verifier` (`grant_onboarding_verifier_privileges`) and restricted runtime `viora_app`: `viora_app` cannot update `external_user_id`, cannot access `managed_invitation_provisions` or `managed_activation_sessions`, and cannot call `record_managed_invitation_provisioning(...)` or `finalize_managed_invitation_activation(...)` (`SECURITY DEFINER`).
- **Administrative Supabase adapter & onboarding workflow:**
  - Implemented `SupabaseAdminClient` (`backend/viora/identity/supabase_admin.py`) using server-only `AUTH_SUPABASE_SECRET_KEY`, strict `AUTH_SUPABASE_REDIRECT_URLS` allowlisting, streaming bounded response reads, `same_password` crash-recovery handling, and separation between definitive errors vs `provisioning_indeterminate`.
  - Added `POST/GET /api/v1/tenants/{tenant_id}/invitations/managed`, `/revoke`, `/reconcile`, and public `/api/v1/auth/invitations/{activate,verify,complete}` with CSRF/Origin checks, rate limiting, and non-consuming GET semantics.
  - Implemented minimal `/auth/activate` frontend route ([ActivationPage.tsx](file:///C:/Users/ANVESH/Projects/VIORA-AI-auth/web/src/features/auth/ActivationPage.tsx)) capturing `#token_hash=...&type=invite` cleanly in parent `PortalRouter` state above tenant epoch remounts and clearing the URL fragment without persistent browser storage.
- **Hosted E2E & manual student frontend verification (`127.0.0.1:55432/viora_test`):**
  - End-to-end live verification via `scripts/hosted_onboarding_e2e.py` passed (`All end-to-end authentication, tenant isolation, refresh rotation, logout, and replay checks PASSED.`): Supabase owner auth -> managed student invite -> Gmail SMTP email delivery -> `/auth/activate` browser verification and password setup -> atomic `external_identities` mapping & `accepted` state -> student login, cross-tenant `403`, refresh rotation, logout `204`, and replay revocation `401`.
  - Manual browser sign-in as the newly activated student confirmed `Hosted Verification College` in `My Institution` and institutional dashboard, `Hosted Verification Student`, `Personal Learning`, `My Classrooms`, and account/sign-out controls. Unpopulated academic fields (`roll_number`, department, section, term, homeroom teacher, enrolled subjects, materials) are expected for a bare auth test tenant with no academic structure seeded.
- **Known production / next-phase limitations:**
  - Public password recovery and password-reset-driven VIORA session revocation remain deferred to **AUTH-3B.3**.
  - Full College Head / admin UI wiring for `POST/GET /tenants/{tenant_id}/invitations/managed` (replacing legacy `/memberships/onboard` in admin pages) remains deferred to **AUTH-4**.
  - Institution branding logos (`Institution` only stores `name`, `active`) and tenant-wide announcements (announcements are offering-scoped `classroom_announcements`) are not yet modeled in the database.
  - Persistent `.env` remains `AUTH_PROVIDER=local` and original development database `viora-ai-db-1` remains untouched.
