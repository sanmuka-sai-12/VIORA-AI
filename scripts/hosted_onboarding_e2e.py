"""Explicitly opt-in hosted verification harness for AUTH-3B.2 managed onboarding.

NEVER executes live Supabase mutations automatically. Requires explicit `--execute-live`
flag and process-local hosted configuration (`. .\\scripts\\hosted_onboarding_env.ps1`).
Never prints secrets, passwords, JWTs, or activation tokens.
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID

import httpx
from dotenv import dotenv_values
from sqlalchemy import create_engine, text

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT / "backend") not in sys.path:
    sys.path.insert(0, str(REPO_ROOT / "backend"))

HOSTED_LOCAL_ENV_PATH = REPO_ROOT / ".env.hosted.local"
DEV_REFRESH_COOKIE = "viora-refresh"
PROD_REFRESH_COOKIE = "__Host-viora-refresh"


def _require_hosted_env() -> tuple[str, str, str]:
    if os.environ.get("AUTH_PROVIDER") != "supabase":
        raise SystemExit(
            "Refusing to run: process-local AUTH_PROVIDER must be 'supabase'. "
            "Run `. .\\scripts\\hosted_onboarding_env.ps1` first (leaving .env at local)."
        )
    supabase_url = os.environ.get("AUTH_SUPABASE_URL", "").strip().rstrip("/")
    anon_key = os.environ.get("AUTH_SUPABASE_ANON_KEY", "").strip()
    secret_key = os.environ.get("AUTH_SUPABASE_SECRET_KEY", "").strip()
    if not supabase_url or not anon_key or not secret_key:
        raise SystemExit(
            "Missing AUTH_SUPABASE_URL, AUTH_SUPABASE_ANON_KEY, or AUTH_SUPABASE_SECRET_KEY in process env."
        )
    if not anon_key.startswith("sb_publishable_") or not secret_key.startswith("sb_secret_"):
        raise SystemExit(
            "Invalid key configuration: expected publishable anon key and secret admin key."
        )
    return supabase_url, anon_key, secret_key


def _extract_refresh_cookie(api: httpx.Client) -> tuple[str, str]:
    for name in (DEV_REFRESH_COOKIE, PROD_REFRESH_COOKIE):
        value = api.cookies.get(name)
        if value:
            return name, value
    raise SystemExit("VIORA auth response did not set HttpOnly refresh cookie.")


def _viora_login(
    api: httpx.Client,
    *,
    email: str,
    password: str,
    frontend_origin: str,
) -> tuple[str, str, str]:
    resp = api.post(
        "/api/v1/auth/login",
        headers={"Origin": frontend_origin, "X-Viora-CSRF": "1"},
        json={"kind": "email", "identifier": email, "password": password},
    )
    if resp.status_code != 200:
        raise SystemExit(
            f"VIORA /api/v1/auth/login failed with HTTP {resp.status_code}: {resp.text}"
        )
    body = resp.json()
    access = body["access_token"]
    cookie_name, refresh_cookie = _extract_refresh_cookie(api)
    return access, cookie_name, refresh_cookie


def _verify_db_state(tenant_id: UUID, student_email: str) -> tuple[str, UUID]:
    if not HOSTED_LOCAL_ENV_PATH.exists():
        raise SystemExit("Missing .env.hosted.local")
    db_env = dotenv_values(HOSTED_LOCAL_ENV_PATH)
    mig_url = db_env.get("MIGRATION_DATABASE_URL")
    if not mig_url:
        raise SystemExit("Missing MIGRATION_DATABASE_URL in .env.hosted.local")

    engine = create_engine(str(mig_url))
    try:
        with engine.connect() as conn:
            row = conn.execute(
                text(
                    "SELECT invitation_id, user_id, status, external_user_id, accepted_at "
                    "FROM account_invitations "
                    "WHERE invited_tenant_id = :t AND invited_email = :em "
                    "ORDER BY created_at DESC LIMIT 1"
                ),
                {"t": tenant_id, "em": student_email},
            ).mappings().first()
            if row is None:
                raise SystemExit("No invitation record found for invited student.")
            if row["status"] != "accepted" or row["accepted_at"] is None:
                raise SystemExit(
                    f"Expected invitation status='accepted', got {row['status']!r}."
                )
            ext_sub = row["external_user_id"]
            uid = UUID(str(row["user_id"]))
            mapped = conn.scalar(
                text("SELECT user_id FROM external_identities WHERE external_subject = :s"),
                {"s": ext_sub},
            )
            if mapped != uid:
                raise SystemExit("external_identities mapping mismatch or missing.")
            user_status = conn.scalar(
                text("SELECT status FROM users WHERE user_id = :u"), {"u": uid}
            )
            mem_status = conn.scalar(
                text(
                    "SELECT status FROM memberships WHERE tenant_id = :t AND user_id = :u"
                ),
                {"t": tenant_id, "u": uid},
            )
            residual = conn.scalar(
                text(
                    "SELECT count(*) FROM managed_activation_sessions "
                    "WHERE invitation_id = :iid AND encrypted_token IS NOT NULL"
                ),
                {"iid": row["invitation_id"]},
            )
            if user_status != "active" or mem_status != "active" or residual != 0:
                raise SystemExit(
                    f"Post-activation invariant check failed: user={user_status}, "
                    f"membership={mem_status}, residual_encrypted_tokens={residual}"
                )
            return str(ext_sub), uid
    finally:
        engine.dispose()


def _delete_invited_supabase_user(
    supabase_url: str, secret_key: str, external_user_id: str, owner_uid: str | None
) -> None:
    UUID(external_user_id)
    if owner_uid and external_user_id == owner_uid:
        raise SystemExit("Safety stop: refusing to delete owner identity.")
    resp = httpx.delete(
        f"{supabase_url}/auth/v1/admin/users/{external_user_id}",
        headers={"apikey": secret_key, "Accept": "application/json"},
        timeout=15.0,
    )
    if resp.status_code not in {200, 204, 404}:
        raise SystemExit(
            f"Failed to delete disposable Supabase test user: HTTP {resp.status_code}"
        )


def run_hosted_e2e(
    *,
    client_factory: Callable[[], httpx.Client],
    primary_tenant: UUID,
    isolated_tenant: UUID,
    owner_email: str,
    owner_password: str,
    student_email: str,
    student_password: str,
    student_name: str,
    frontend_origin: str,
    wait_for_activation: Callable[[UUID, str, UUID], None],
    verify_db_fn: Callable[[UUID, str], tuple[str, UUID]] = _verify_db_state,
    resume_invitation_id: UUID | None = None,
) -> dict[str, Any]:
    csrf_headers = {"Origin": frontend_origin, "X-Viora-CSRF": "1"}

    with client_factory() as owner_api, client_factory() as student_api:
        print("1. Authenticating owner against VIORA (Supabase-backed provider)...")
        owner_access, _, _ = _viora_login(
            owner_api,
            email=owner_email,
            password=owner_password,
            frontend_origin=frontend_origin,
        )

        if resume_invitation_id is not None:
            print(f"2. Resuming existing managed invitation {resume_invitation_id} (no new identity or email)...")
            inv_list = owner_api.get(
                f"/api/v1/tenants/{primary_tenant}/invitations/managed",
                headers={"Authorization": f"Bearer {owner_access}"},
            )
            if inv_list.status_code != 200:
                raise SystemExit(
                    f"Failed to read managed invitations list: HTTP {inv_list.status_code}"
                )
            matched = [
                row
                for row in inv_list.json()
                if row["invitation_id"] == str(resume_invitation_id)
            ]
            if not matched:
                raise SystemExit(
                    f"Invitation {resume_invitation_id} not found in tenant {primary_tenant}."
                )
            existing = matched[0]
            if existing.get("email", "").strip().lower() != student_email:
                raise SystemExit(
                    "Existing invitation email does not match --student-email."
                )
            current_status = existing.get("status")
            invitation_id = resume_invitation_id
            if current_status == "awaiting_activation":
                print(
                    f"   Existing invitation found in status='{current_status}'. Proceeding to browser activation..."
                )
                wait_for_activation(primary_tenant, student_email, invitation_id)
            elif current_status == "accepted":
                print(
                    "   Existing invitation is already accepted; skipping email activation step."
                )
            else:
                raise SystemExit(
                    f"Cannot resume invitation {invitation_id} in status '{current_status}'. "
                    "Use clean-test reset before creating a new invitation."
                )
        else:
            print("2. Creating managed student invitation & triggering hosted Supabase invite email...")
            inv_resp = owner_api.post(
                f"/api/v1/tenants/{primary_tenant}/invitations/managed",
                headers={"Authorization": f"Bearer {owner_access}"},
                json={
                    "email": student_email,
                    "display_name": student_name,
                    "role": "student",
                    "redirect_to": f"{frontend_origin}/auth/activate",
                },
            )
            if inv_resp.status_code != 201:
                raise SystemExit(
                    f"Managed invitation creation failed: HTTP {inv_resp.status_code} {inv_resp.text}"
                )
            inv_data = inv_resp.json()
            if inv_data.get("status") != "awaiting_activation":
                raise SystemExit(
                    f"Expected invitation status 'awaiting_activation', got {inv_data.get('status')!r}"
                )
            invitation_id = UUID(inv_data["invitation_id"])
            print(
                f"   Invitation created: id={invitation_id} status={inv_data['status']}"
            )

            wait_for_activation(primary_tenant, student_email, invitation_id)

        print("4. Verifying disposable PostgreSQL activation & mapping state...")
        ext_sub, student_uid = verify_db_fn(primary_tenant, student_email)
        inv_list = owner_api.get(
            f"/api/v1/tenants/{primary_tenant}/invitations/managed",
            headers={"Authorization": f"Bearer {owner_access}"},
        )
        if inv_list.status_code != 200:
            raise SystemExit(
                f"Failed to read managed invitations list: HTTP {inv_list.status_code}"
            )
        matched = [row for row in inv_list.json() if row["invitation_id"] == str(invitation_id)]
        if not matched or matched[0]["status"] != "accepted":
            raise SystemExit("Invitation list does not reflect accepted state.")
        print(
            "   Database and API invariants verified (accepted, active user & membership, mapped subject, no residual encrypted token)."
        )

        print("5. Verifying student login, tenant isolation, refresh rotation, logout, and replay rejection...")
        student_access, cookie_name, _ = _viora_login(
            student_api,
            email=student_email,
            password=student_password,
            frontend_origin=frontend_origin,
        )

        me_ok = student_api.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {student_access}"},
        )
        if me_ok.status_code != 200 or me_ok.json().get("user_id") != str(student_uid):
            raise SystemExit(f"/api/v1/auth/me verification failed: HTTP {me_ok.status_code}")

        own_classrooms = student_api.get(
            f"/api/v1/tenants/{primary_tenant}/my-classrooms",
            headers={"Authorization": f"Bearer {student_access}"},
        )
        if own_classrooms.status_code != 200:
            raise SystemExit(
                f"Expected HTTP 200 for student own-tenant my-classrooms, got {own_classrooms.status_code}"
            )
        cross_classrooms = student_api.get(
            f"/api/v1/tenants/{isolated_tenant}/my-classrooms",
            headers={"Authorization": f"Bearer {student_access}"},
        )
        if cross_classrooms.status_code != 403:
            raise SystemExit(
                f"Expected HTTP 403 for cross-tenant my-classrooms, got {cross_classrooms.status_code}"
            )
        cross_memberships = student_api.get(
            f"/api/v1/tenants/{isolated_tenant}/memberships",
            headers={"Authorization": f"Bearer {student_access}"},
        )
        if cross_memberships.status_code != 403:
            raise SystemExit(
                f"Expected HTTP 403 for cross-tenant memberships, got {cross_memberships.status_code}"
            )

        rot1 = student_api.post("/api/v1/auth/refresh", headers=csrf_headers)
        if rot1.status_code != 200:
            raise SystemExit(f"Refresh rotation failed: HTTP {rot1.status_code}")
        rotated_access = rot1.json()["access_token"]
        me_after_rot = student_api.get(
            "/api/v1/auth/me",
            headers={"Authorization": f"Bearer {rotated_access}"},
        )
        if me_after_rot.status_code != 200:
            raise SystemExit(f"/api/v1/auth/me failed after refresh: HTTP {me_after_rot.status_code}")

        out = student_api.post(
            "/api/v1/auth/logout",
            headers={**csrf_headers, "Authorization": f"Bearer {rotated_access}"},
        )
        if out.status_code != 204:
            raise SystemExit(f"Expected HTTP 204 from logout, got {out.status_code}")
        if (
            student_api.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {rotated_access}"},
            ).status_code
            != 401
        ):
            raise SystemExit("Expected HTTP 401 on /api/v1/auth/me after logout.")
        if student_api.post("/api/v1/auth/refresh", headers=csrf_headers).status_code != 401:
            raise SystemExit("Expected HTTP 401 on /api/v1/auth/refresh after logout.")

    with client_factory() as replay_session_api, client_factory() as stale_client:
        _, s2_cookie_name, s2_refresh_before = _viora_login(
            replay_session_api,
            email=student_email,
            password=student_password,
            frontend_origin=frontend_origin,
        )
        s2_rot = replay_session_api.post("/api/v1/auth/refresh", headers=csrf_headers)
        if s2_rot.status_code != 200:
            raise SystemExit(f"Second session refresh failed: HTTP {s2_rot.status_code}")
        s2_rotated_access = s2_rot.json()["access_token"]
        stale_client.cookies.set(s2_cookie_name, s2_refresh_before)
        replay = stale_client.post("/api/v1/auth/refresh", headers=csrf_headers)
        if replay.status_code != 401:
            raise SystemExit(f"Expected HTTP 401 on refresh replay, got {replay.status_code}")
        if (
            replay_session_api.get(
                "/api/v1/auth/me",
                headers={"Authorization": f"Bearer {s2_rotated_access}"},
            ).status_code
            != 401
        ):
            raise SystemExit("Expected session revocation after refresh token replay.")

    print(
        "   All end-to-end authentication, tenant isolation, refresh rotation, logout, and replay checks PASSED."
    )
    return {
        "invitation_id": invitation_id,
        "external_user_id": ext_sub,
        "student_user_id": student_uid,
        "cookie_name": cookie_name,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Opt-in hosted AUTH-3B.2 E2E verifier.")
    parser.add_argument(
        "--execute-live",
        action="store_true",
        help="Required flag to run live Supabase flow.",
    )
    parser.add_argument("--api-base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--frontend-origin", default="http://localhost:5173")
    parser.add_argument("--tenant-id", required=True, help="Primary seeded institution UUID.")
    parser.add_argument(
        "--isolated-tenant-id", required=True, help="Isolated peer institution UUID."
    )
    parser.add_argument("--owner-email", required=True)
    parser.add_argument("--student-email", required=True)
    parser.add_argument("--student-name", default="Hosted Verification Student")
    parser.add_argument(
        "--resume-invitation-id",
        default=None,
        help="Resume an existing managed invitation UUID without provisioning or sending a new email.",
    )
    parser.add_argument("--cleanup-supabase-student", action="store_true")
    args = parser.parse_args()

    if not args.execute_live:
        raise SystemExit(
            "Pass --execute-live explicitly to confirm hosted Supabase execution."
        )

    supabase_url, _, secret_key = _require_hosted_env()
    primary_tenant = UUID(args.tenant_id)
    isolated_tenant = UUID(args.isolated_tenant_id)
    owner_email = args.owner_email.strip().lower()
    student_email = args.student_email.strip().lower()
    if owner_email == student_email:
        raise SystemExit("Student email must be distinct from the owner email.")

    owner_password = getpass.getpass("Enter owner Supabase password: ")
    student_password = getpass.getpass(
        "Enter the new password you will set for student during browser activation: "
    )

    api_base = args.api_base_url.rstrip("/")

    def _make_client() -> httpx.Client:
        return httpx.Client(base_url=api_base, timeout=20.0)

    def _prompt_browser_step(
        _tenant_id: UUID, email: str, _invitation_id: UUID
    ) -> None:
        print("\n3. Manual browser step:")
        print(f"   - Open inbox for {email}")
        print(
            f"   - Open the invitation link pointing to {args.frontend_origin}/auth/activate#token_hash=...&type=invite"
        )
        print("   - Set the student password in the browser UI and wait for 'Account activated'")
        input("   Press Enter AFTER completing browser activation... ")

    result = run_hosted_e2e(
        client_factory=_make_client,
        primary_tenant=primary_tenant,
        isolated_tenant=isolated_tenant,
        owner_email=owner_email,
        owner_password=owner_password,
        student_email=student_email,
        student_password=student_password,
        student_name=args.student_name,
        frontend_origin=args.frontend_origin,
        wait_for_activation=_prompt_browser_step,
        verify_db_fn=_verify_db_state,
        resume_invitation_id=(
            UUID(args.resume_invitation_id) if args.resume_invitation_id else None
        ),
    )

    if args.cleanup_supabase_student and result.get("external_user_id"):
        _delete_invited_supabase_user(
            supabase_url,
            secret_key,
            str(result["external_user_id"]),
            os.environ.get("AUTH3A_TEST_UID"),
        )
        print("   Deleted disposable Supabase invited student identity.")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
