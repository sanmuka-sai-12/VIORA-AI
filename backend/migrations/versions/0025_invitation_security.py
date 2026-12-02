"""Isolate invitations and separate activation from membership consent; no data rewrite."""

import sqlalchemy as sa
from alembic import op

revision = "0025_invitation_security"
down_revision = "0024_evaluations_results"
branch_labels = None
depends_on = None

TENANT = (
    "invited_tenant_id = NULLIF(current_setting('viora.tenant_id', true), '')::uuid"
)
TOKEN = "token_hash = NULLIF(current_setting('viora.invitation_hash', true), '')"


def upgrade() -> None:
    op.add_column("account_invitations", sa.Column("purpose", sa.Text(), nullable=True))
    op.add_column(
        "account_invitations", sa.Column("invited_email", sa.Text(), nullable=True)
    )
    op.add_column(
        "memberships", sa.Column("consent_required", sa.Boolean(), nullable=True)
    )
    op.create_check_constraint(
        "ck_account_invitation_purpose",
        "account_invitations",
        "purpose IS NULL OR purpose IN ('activation', 'membership')",
    )
    op.create_check_constraint(
        "ck_account_invitation_email",
        "account_invitations",
        "invited_email IS NULL OR (invited_email = lower(btrim(invited_email)) AND invited_email <> '')",
    )
    op.execute("ALTER TABLE account_invitations ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE account_invitations FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY invitation_read ON account_invitations FOR SELECT USING ({TENANT} OR {TOKEN})"
    )
    op.execute(
        f"CREATE POLICY invitation_issue ON account_invitations FOR INSERT WITH CHECK ({TENANT})"
    )
    op.execute(
        f"CREATE POLICY invitation_redeem ON account_invitations FOR UPDATE USING ({TOKEN} AND accepted_at IS NULL) WITH CHECK ({TOKEN} OR {TENANT})"
    )
    # Restrict already-provisioned application roles as well as future grants.
    # No SECURITY DEFINER functions, broad token-table access, or data backfill.
    op.execute("""
        DO $migration$
        DECLARE target record; grantee_name text; namespace text := current_schema();
        BEGIN
          FOR target IN
            SELECT DISTINCT acl.grantee
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace,
                 LATERAL aclexplode(c.relacl) acl
            WHERE n.nspname = namespace AND c.relname = 'account_invitations'
              AND acl.grantee <> c.relowner
              AND acl.privilege_type IN ('INSERT', 'UPDATE', 'DELETE')
          LOOP
            grantee_name := CASE WHEN target.grantee = 0 THEN 'PUBLIC'
                                ELSE quote_ident(pg_get_userbyid(target.grantee)) END;
            EXECUTE format('REVOKE ALL ON TABLE %I.account_invitations FROM %s', namespace, grantee_name);
            IF target.grantee <> 0 THEN
              EXECUTE format('GRANT SELECT, INSERT ON TABLE %I.account_invitations TO %s', namespace, grantee_name);
              EXECUTE format('GRANT UPDATE (accepted_at) ON TABLE %I.account_invitations TO %s', namespace, grantee_name);
            END IF;
            EXECUTE format('REVOKE INSERT, UPDATE, DELETE ON TABLE %I.verified_identity_attributes FROM %s', namespace, grantee_name);
          END LOOP;
        END $migration$;
    """)


def downgrade() -> None:
    op.execute("""
        DO $migration$
        DECLARE target record; grantee_name text; namespace text := current_schema();
        BEGIN
          FOR target IN
            SELECT DISTINCT acl.grantee
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace,
                 LATERAL aclexplode(c.relacl) acl
            WHERE n.nspname = namespace AND c.relname = 'account_invitations'
              AND acl.grantee <> c.relowner AND acl.grantee <> 0
              AND acl.privilege_type IN ('INSERT', 'UPDATE')
          LOOP
            grantee_name := quote_ident(pg_get_userbyid(target.grantee));
            EXECUTE format('GRANT SELECT, INSERT, UPDATE, DELETE ON TABLE %I.account_invitations TO %s', namespace, grantee_name);
            EXECUTE format('GRANT SELECT, INSERT ON TABLE %I.verified_identity_attributes TO %s', namespace, grantee_name);
          END LOOP;
        END $migration$;
    """)
    op.execute("DROP POLICY invitation_redeem ON account_invitations")
    op.execute("DROP POLICY invitation_issue ON account_invitations")
    op.execute("DROP POLICY invitation_read ON account_invitations")
    op.execute("ALTER TABLE account_invitations NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE account_invitations DISABLE ROW LEVEL SECURITY")
    op.drop_constraint(
        "ck_account_invitation_email", "account_invitations", type_="check"
    )
    op.drop_constraint(
        "ck_account_invitation_purpose", "account_invitations", type_="check"
    )
    op.drop_column("memberships", "consent_required")
    op.drop_column("account_invitations", "invited_email")
    op.drop_column("account_invitations", "purpose")
