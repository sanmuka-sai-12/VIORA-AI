"""Allow local non-provider activation invitations in invitation_issue RLS policy."""

from alembic import op

revision = "0028_local_activation_policy"
down_revision = "0027_managed_onboarding"
branch_labels = None
depends_on = None

TENANT = (
    "invited_tenant_id = NULLIF(current_setting('viora.tenant_id', true), '')::uuid"
)


def upgrade() -> None:
    op.execute("DROP POLICY IF EXISTS invitation_issue ON account_invitations")
    op.execute(
        f"CREATE POLICY invitation_issue ON account_invitations FOR INSERT "
        f"WITH CHECK ({TENANT} AND external_user_id IS NULL AND accepted_at IS NULL "
        f"AND activated_at IS NULL AND revoked_at IS NULL "
        f"AND ("
        f"status = 'provisioning' "
        f"OR (status = 'pending' AND provider IS NULL AND issuer IS NULL)"
        f"))"
    )


def downgrade() -> None:
    op.execute("DROP POLICY IF EXISTS invitation_issue ON account_invitations")
    op.execute(
        f"CREATE POLICY invitation_issue ON account_invitations FOR INSERT "
        f"WITH CHECK ({TENANT} AND external_user_id IS NULL AND accepted_at IS NULL "
        f"AND activated_at IS NULL AND revoked_at IS NULL "
        f"AND status IN ('pending', 'provisioning') "
        f"AND (purpose IS DISTINCT FROM 'activation' OR status = 'provisioning'))"
    )
