"""Add restricted external identity bindings without changing existing identities."""

import sqlalchemy as sa
from alembic import op

revision = "0026_external_identities"
down_revision = "0025_invitation_security"
branch_labels = None
depends_on = None

# Fixed historical bounds keep the composite B-tree key within PostgreSQL limits.
PROVIDER_NAME_LENGTH = 64
ISSUER_LENGTH = 256
EXTERNAL_SUBJECT_LENGTH = 255


def upgrade() -> None:
    op.create_table(
        "external_identities",
        sa.Column("provider", sa.String(PROVIDER_NAME_LENGTH), primary_key=True),
        sa.Column("issuer", sa.String(ISSUER_LENGTH), primary_key=True),
        sa.Column(
            "external_subject", sa.String(EXTERNAL_SUBJECT_LENGTH), primary_key=True
        ),
        sa.Column(
            "user_id",
            sa.Uuid(),
            sa.ForeignKey("users.user_id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.UniqueConstraint(
            "provider", "issuer", "user_id", name="uq_external_identity_user"
        ),
        sa.CheckConstraint(
            "provider = btrim(provider) AND provider <> ''", name="ck_external_provider"
        ),
        sa.CheckConstraint(
            "issuer = btrim(issuer) AND issuer <> ''", name="ck_external_issuer"
        ),
        sa.CheckConstraint("btrim(external_subject) <> ''", name="ck_external_subject"),
    )
    # Remove inherited default grants, then preserve existing identity-reader roles.
    # Global pre-login lookup cannot depend on a tenant or authenticated actor GUC.
    op.execute("""
        DO $migration$
        DECLARE target record; namespace text := current_schema();
        BEGIN
          EXECUTE format('REVOKE ALL ON TABLE %I.external_identities FROM PUBLIC', namespace);
          FOR target IN
            SELECT DISTINCT acl.grantee
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace,
                 LATERAL aclexplode(c.relacl) acl
            WHERE n.nspname=namespace AND c.relname='external_identities'
              AND acl.grantee <> c.relowner AND acl.grantee <> 0
          LOOP
            EXECUTE format('REVOKE ALL ON TABLE %I.external_identities FROM %I',
                           namespace, pg_get_userbyid(target.grantee));
          END LOOP;
          FOR target IN
            SELECT DISTINCT acl.grantee
            FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace,
                 LATERAL aclexplode(c.relacl) acl
            WHERE n.nspname=namespace AND c.relname='verified_identity_attributes'
              AND acl.privilege_type='SELECT'
              AND acl.grantee <> c.relowner AND acl.grantee <> 0
          LOOP
            EXECUTE format('GRANT SELECT ON TABLE %I.external_identities TO %I',
                           namespace, pg_get_userbyid(target.grantee));
          END LOOP;
        END $migration$;
    """)


def downgrade() -> None:
    op.execute("LOCK TABLE external_identities IN ACCESS EXCLUSIVE MODE")
    op.execute("""
        DO $migration$
        BEGIN
          IF EXISTS (SELECT 1 FROM external_identities) THEN
            RAISE EXCEPTION 'Existing external identity bindings require a reviewed forward migration';
          END IF;
        END $migration$;
    """)
    op.drop_table("external_identities")
