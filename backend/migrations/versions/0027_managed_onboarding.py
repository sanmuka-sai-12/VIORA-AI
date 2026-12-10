"""Extend account_invitations, add encrypted activation sessions, and harden finalization."""

import sqlalchemy as sa
from alembic import op

revision = "0027_managed_onboarding"
down_revision = "0026_external_identities"
branch_labels = None
depends_on = None

PROVIDER_NAME_LENGTH = 64
ISSUER_LENGTH = 256
EXTERNAL_SUBJECT_LENGTH = 255

TENANT = (
    "invited_tenant_id = NULLIF(current_setting('viora.tenant_id', true), '')::uuid"
)
TOKEN = "token_hash = NULLIF(current_setting('viora.invitation_hash', true), '')"
EXTERNAL_SUBJECT = (
    "external_user_id = NULLIF(current_setting('viora.external_subject', true), '')"
)


def upgrade() -> None:
    op.add_column(
        "account_invitations", sa.Column("intended_role", sa.Text(), nullable=True)
    )
    op.add_column(
        "account_invitations",
        sa.Column(
            "invited_by_user_id",
            sa.Uuid(),
            sa.ForeignKey("users.user_id", ondelete="RESTRICT"),
            nullable=True,
        ),
    )
    op.add_column(
        "account_invitations",
        sa.Column("provider", sa.String(PROVIDER_NAME_LENGTH), nullable=True),
    )
    op.add_column(
        "account_invitations",
        sa.Column("issuer", sa.String(ISSUER_LENGTH), nullable=True),
    )
    op.add_column(
        "account_invitations",
        sa.Column(
            "external_user_id", sa.String(EXTERNAL_SUBJECT_LENGTH), nullable=True
        ),
    )
    op.add_column(
        "account_invitations",
        sa.Column("status", sa.Text(), nullable=False, server_default="pending"),
    )
    op.add_column(
        "account_invitations",
        sa.Column("activated_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "account_invitations",
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "account_invitations",
        sa.Column(
            "provisioning_attempts", sa.Integer(), nullable=False, server_default="0"
        ),
    )
    op.add_column(
        "account_invitations",
        sa.Column("last_attempt_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.add_column(
        "account_invitations",
        sa.Column("failure_code", sa.Text(), nullable=True),
    )
    op.add_column(
        "account_invitations",
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
    )

    # Backfill lifecycle status on pre-existing 0025 rows before creating partial unique indexes.
    op.execute("""
        UPDATE account_invitations
        SET status = 'accepted',
            activated_at = accepted_at,
            updated_at = COALESCE(accepted_at, created_at)
        WHERE accepted_at IS NOT NULL;
    """)
    op.execute("""
        UPDATE account_invitations
        SET status = 'expired',
            updated_at = now()
        WHERE accepted_at IS NULL AND expires_at <= now();
    """)
    op.execute("""
        WITH ranked AS (
            SELECT invitation_id,
                   row_number() OVER (
                       PARTITION BY invited_tenant_id, invited_email
                       ORDER BY created_at DESC, invitation_id DESC
                   ) AS rn
            FROM account_invitations
            WHERE status = 'pending'
              AND invited_tenant_id IS NOT NULL
              AND invited_email IS NOT NULL
        )
        UPDATE account_invitations AS ai
        SET status = 'expired',
            updated_at = now()
        FROM ranked
        WHERE ai.invitation_id = ranked.invitation_id
          AND ranked.rn > 1;
    """)

    op.create_check_constraint(
        "ck_account_invitation_status",
        "account_invitations",
        "status IN ('pending', 'provisioning', 'awaiting_activation', 'accepted', 'expired', 'revoked', 'failed', 'provisioning_indeterminate')",
    )
    op.create_index(
        "uq_account_invitations_active_tenant_email",
        "account_invitations",
        ["invited_tenant_id", "invited_email"],
        unique=True,
        postgresql_where=sa.text(
            "status IN ('pending', 'provisioning', 'awaiting_activation', 'provisioning_indeterminate') "
            "AND invited_tenant_id IS NOT NULL AND invited_email IS NOT NULL"
        ),
    )
    op.create_index(
        "uq_account_invitations_external_user",
        "account_invitations",
        ["provider", "issuer", "external_user_id"],
        unique=True,
        postgresql_where=sa.text(
            "provider IS NOT NULL AND issuer IS NOT NULL AND external_user_id IS NOT NULL "
            "AND status IN ('awaiting_activation', 'accepted')"
        ),
    )

    op.create_table(
        "managed_invitation_provisions",
        sa.Column(
            "invitation_id",
            sa.Uuid(),
            sa.ForeignKey("account_invitations.invitation_id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column("tenant_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("provider", sa.String(PROVIDER_NAME_LENGTH), nullable=False),
        sa.Column("issuer", sa.String(ISSUER_LENGTH), nullable=False),
        sa.Column(
            "external_user_id", sa.String(EXTERNAL_SUBJECT_LENGTH), nullable=False
        ),
        sa.Column("provisioned_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.execute("ALTER TABLE managed_invitation_provisions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE managed_invitation_provisions FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY provision_read ON managed_invitation_provisions FOR SELECT "
        f"USING ({EXTERNAL_SUBJECT} OR tenant_id = NULLIF(current_setting('viora.tenant_id', true), '')::uuid)"
    )
    op.execute(
        f"CREATE POLICY provision_write ON managed_invitation_provisions FOR INSERT "
        f"WITH CHECK ({EXTERNAL_SUBJECT} AND tenant_id = NULLIF(current_setting('viora.tenant_id', true), '')::uuid)"
    )

    op.create_table(
        "managed_activation_sessions",
        sa.Column("jti_hash", sa.Text(), primary_key=True),
        sa.Column(
            "invitation_id",
            sa.Uuid(),
            sa.ForeignKey("account_invitations.invitation_id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "external_subject", sa.String(EXTERNAL_SUBJECT_LENGTH), nullable=False
        ),
        sa.Column("email", sa.Text(), nullable=False),
        sa.Column("provider", sa.String(PROVIDER_NAME_LENGTH), nullable=False),
        sa.Column("issuer", sa.String(ISSUER_LENGTH), nullable=False),
        sa.Column("encrypted_token", sa.Text(), nullable=True),
        sa.Column(
            "password_attempted_at", sa.DateTime(timezone=True), nullable=True
        ),
        sa.Column(
            "password_set", sa.Boolean(), nullable=False, server_default=sa.false()
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("consumed_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.create_index(
        "ix_managed_activation_sessions_expires_at",
        "managed_activation_sessions",
        ["expires_at"],
    )

    op.execute("DROP POLICY IF EXISTS invitation_issue ON account_invitations")
    op.execute(
        f"CREATE POLICY invitation_issue ON account_invitations FOR INSERT "
        f"WITH CHECK ({TENANT} AND external_user_id IS NULL AND accepted_at IS NULL "
        f"AND activated_at IS NULL AND revoked_at IS NULL "
        f"AND status IN ('pending', 'provisioning') "
        f"AND (purpose IS DISTINCT FROM 'activation' OR status = 'provisioning'))"
    )
    op.execute("DROP POLICY IF EXISTS invitation_read ON account_invitations")
    op.execute(
        f"CREATE POLICY invitation_read ON account_invitations FOR SELECT "
        f"USING ({TENANT} OR {TOKEN} OR {EXTERNAL_SUBJECT})"
    )
    op.execute("DROP POLICY IF EXISTS invitation_redeem ON account_invitations")
    op.execute(
        f"CREATE POLICY invitation_redeem ON account_invitations FOR UPDATE "
        f"USING (({TOKEN} OR {TENANT}) AND accepted_at IS NULL AND revoked_at IS NULL) "
        f"WITH CHECK (({TOKEN} AND status = 'pending' AND external_user_id IS NULL) "
        f"OR ({TENANT} AND status IN ('pending', 'provisioning', 'provisioning_indeterminate', 'failed', 'expired', 'revoked') "
        f"AND accepted_at IS NULL AND activated_at IS NULL))"
    )

    op.execute("""
        DO $migration$
        DECLARE
          target record;
          grantee_name text;
          namespace text := current_schema();
        BEGIN
          EXECUTE format($fn$
            CREATE OR REPLACE FUNCTION %I.record_managed_invitation_provisioning(
              p_invitation_id uuid,
              p_provider text,
              p_issuer text,
              p_external_user_id text,
              p_email text
            ) RETURNS void
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = pg_catalog, %I
            AS $body$
            DECLARE
              v_inv %I.account_invitations%%ROWTYPE;
              v_prov %I.managed_invitation_provisions%%ROWTYPE;
              v_norm_email text := lower(btrim(p_email));
              v_now timestamptz := now();
            BEGIN
              IF p_external_user_id IS NULL OR btrim(p_external_user_id) = '' THEN
                RAISE EXCEPTION 'External user ID is required' USING ERRCODE = 'P0001';
              END IF;

              SELECT * INTO v_inv
              FROM %I.account_invitations
              WHERE invitation_id = p_invitation_id
              FOR UPDATE;

              IF NOT FOUND THEN
                RAISE EXCEPTION 'Invitation not found' USING ERRCODE = 'P0001';
              END IF;

              IF v_inv.purpose IS DISTINCT FROM 'activation'
                 OR v_inv.status NOT IN ('provisioning', 'provisioning_indeterminate')
                 OR v_inv.revoked_at IS NOT NULL
                 OR v_inv.accepted_at IS NOT NULL
                 OR v_inv.expires_at <= v_now
                 OR v_inv.invited_tenant_id IS NULL
                 OR v_inv.provider IS DISTINCT FROM p_provider
                 OR v_inv.issuer IS DISTINCT FROM p_issuer
                 OR v_inv.invited_email IS NULL
                 OR v_inv.invited_email <> v_norm_email
                 OR (v_inv.external_user_id IS NOT NULL AND v_inv.external_user_id <> p_external_user_id) THEN
                RAISE EXCEPTION 'Invitation is not eligible for provisioning binding' USING ERRCODE = 'P0001';
              END IF;

              PERFORM set_config('viora.external_subject', p_external_user_id, true);
              PERFORM set_config('viora.tenant_id', v_inv.invited_tenant_id::text, true);

              SELECT * INTO v_prov
              FROM %I.managed_invitation_provisions
              WHERE invitation_id = p_invitation_id
              FOR UPDATE;

              IF FOUND THEN
                IF v_prov.tenant_id IS DISTINCT FROM v_inv.invited_tenant_id
                   OR v_prov.user_id IS DISTINCT FROM v_inv.user_id
                   OR v_prov.email IS DISTINCT FROM v_norm_email
                   OR v_prov.provider IS DISTINCT FROM p_provider
                   OR v_prov.issuer IS DISTINCT FROM p_issuer
                   OR v_prov.external_user_id IS DISTINCT FROM p_external_user_id THEN
                  RAISE EXCEPTION 'Conflicting provisioning provenance' USING ERRCODE = '23505';
                END IF;
              ELSE
                INSERT INTO %I.managed_invitation_provisions (
                  invitation_id, tenant_id, user_id, email, provider, issuer, external_user_id, provisioned_at
                )
                VALUES (
                  p_invitation_id, v_inv.invited_tenant_id, v_inv.user_id, v_norm_email,
                  p_provider, p_issuer, p_external_user_id, v_now
                );
              END IF;

              UPDATE %I.account_invitations
              SET external_user_id = p_external_user_id,
                  status = 'awaiting_activation',
                  failure_code = NULL,
                  updated_at = v_now
              WHERE invitation_id = p_invitation_id;
            END;
            $body$;
          $fn$,
            namespace, namespace,
            namespace, namespace,
            namespace, namespace, namespace, namespace
          );

          EXECUTE format($fn$
            CREATE OR REPLACE FUNCTION %I.finalize_managed_invitation_activation(
              p_invitation_id uuid,
              p_provider text,
              p_issuer text,
              p_external_subject text,
              p_email text
            ) RETURNS uuid
            LANGUAGE plpgsql
            SECURITY DEFINER
            SET search_path = pg_catalog, %I
            AS $body$
            DECLARE
              v_inv %I.account_invitations%%ROWTYPE;
              v_prov %I.managed_invitation_provisions%%ROWTYPE;
              v_user %I.users%%ROWTYPE;
              v_mem %I.memberships%%ROWTYPE;
              v_norm_email text := lower(btrim(p_email));
              v_existing_email_uid uuid;
              v_conflict_uid uuid;
              v_now timestamptz := now();
            BEGIN
              SELECT * INTO v_inv
              FROM %I.account_invitations
              WHERE invitation_id = p_invitation_id
              FOR UPDATE;

              IF NOT FOUND THEN
                RAISE EXCEPTION 'Invitation not found' USING ERRCODE = 'P0001';
              END IF;

              IF v_inv.purpose IS DISTINCT FROM 'activation'
                 OR v_inv.status <> 'awaiting_activation'
                 OR v_inv.revoked_at IS NOT NULL
                 OR v_inv.accepted_at IS NOT NULL
                 OR v_inv.expires_at <= v_now
                 OR v_inv.invited_tenant_id IS NULL
                 OR v_inv.provider IS DISTINCT FROM p_provider
                 OR v_inv.issuer IS DISTINCT FROM p_issuer
                 OR v_inv.external_user_id IS NULL
                 OR v_inv.external_user_id <> p_external_subject
                 OR v_inv.invited_email IS NULL
                 OR v_inv.invited_email <> v_norm_email THEN
                RAISE EXCEPTION 'Invitation is not eligible for activation' USING ERRCODE = 'P0001';
              END IF;

              PERFORM set_config('viora.external_subject', p_external_subject, true);
              PERFORM set_config('viora.tenant_id', v_inv.invited_tenant_id::text, true);

              SELECT * INTO v_prov
              FROM %I.managed_invitation_provisions
              WHERE invitation_id = p_invitation_id
              FOR UPDATE;

              IF NOT FOUND
                 OR v_prov.tenant_id IS DISTINCT FROM v_inv.invited_tenant_id
                 OR v_prov.user_id IS DISTINCT FROM v_inv.user_id
                 OR v_prov.email IS DISTINCT FROM v_norm_email
                 OR v_prov.provider IS DISTINCT FROM p_provider
                 OR v_prov.issuer IS DISTINCT FROM p_issuer
                 OR v_prov.external_user_id IS DISTINCT FROM p_external_subject THEN
                RAISE EXCEPTION 'Missing or mismatched trusted provisioning record' USING ERRCODE = 'P0001';
              END IF;

              SELECT * INTO v_user
              FROM %I.users
              WHERE user_id = v_inv.user_id
              FOR UPDATE;

              IF NOT FOUND OR v_user.status <> 'pending' THEN
                RAISE EXCEPTION 'Target user is ineligible' USING ERRCODE = 'P0001';
              END IF;

              SELECT * INTO v_mem
              FROM %I.memberships
              WHERE tenant_id = v_inv.invited_tenant_id
                AND user_id = v_inv.user_id
              FOR UPDATE;

              IF NOT FOUND OR v_mem.status <> 'invited' THEN
                RAISE EXCEPTION 'Membership is not in invited state' USING ERRCODE = 'P0001';
              END IF;

              SELECT user_id INTO v_conflict_uid
              FROM %I.external_identities
              WHERE (provider = p_provider AND issuer = p_issuer AND external_subject = p_external_subject)
                 OR (provider = p_provider AND issuer = p_issuer AND user_id = v_inv.user_id)
              LIMIT 1;

              IF FOUND AND v_conflict_uid <> v_inv.user_id THEN
                RAISE EXCEPTION 'Conflicting external identity mapping' USING ERRCODE = '23505';
              END IF;

              SELECT user_id INTO v_existing_email_uid
              FROM %I.verified_identity_attributes
              WHERE kind = 'email' AND normalized_value = v_norm_email;

              IF FOUND AND v_existing_email_uid <> v_inv.user_id THEN
                RAISE EXCEPTION 'Conflicting verified email attribute' USING ERRCODE = '23505';
              END IF;

              IF NOT FOUND THEN
                INSERT INTO %I.verified_identity_attributes (user_id, kind, normalized_value, verified_at)
                VALUES (v_inv.user_id, 'email', v_norm_email, v_now);
              END IF;

              INSERT INTO %I.external_identities (provider, issuer, external_subject, user_id, created_at)
              VALUES (p_provider, p_issuer, p_external_subject, v_inv.user_id, v_now)
              ON CONFLICT (provider, issuer, external_subject) DO NOTHING;

              UPDATE %I.users
              SET status = 'active'
              WHERE user_id = v_inv.user_id;

              UPDATE %I.memberships
              SET status = 'active', consent_required = false
              WHERE tenant_id = v_inv.invited_tenant_id AND user_id = v_inv.user_id;

              UPDATE %I.account_invitations
              SET status = 'accepted',
                  accepted_at = v_now,
                  activated_at = v_now,
                  updated_at = v_now
              WHERE invitation_id = v_inv.invitation_id;

              RETURN v_inv.user_id;
            END;
            $body$;
          $fn$,
            namespace, namespace,
            namespace, namespace, namespace, namespace,
            namespace, namespace, namespace, namespace,
            namespace, namespace, namespace,
            namespace, namespace, namespace, namespace
          );

          EXECUTE format('REVOKE ALL ON FUNCTION %I.record_managed_invitation_provisioning(uuid, text, text, text, text) FROM PUBLIC', namespace);
          EXECUTE format('REVOKE ALL ON FUNCTION %I.finalize_managed_invitation_activation(uuid, text, text, text, text) FROM PUBLIC', namespace);
          EXECUTE format('REVOKE ALL ON TABLE %I.managed_activation_sessions FROM PUBLIC', namespace);
          EXECUTE format('REVOKE ALL ON TABLE %I.managed_invitation_provisions FROM PUBLIC', namespace);

          -- Runtime roles retain narrow account_invitations lifecycle updates only (never external_user_id);
          -- they never receive EXECUTE on SECURITY DEFINER helpers or access to verifier tables.
          FOR target IN
            SELECT DISTINCT acl.grantee
            FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace,
                 LATERAL aclexplode(c.relacl) acl
            WHERE n.nspname = namespace AND c.relname = 'account_invitations'
              AND acl.grantee <> c.relowner AND acl.grantee <> 0
              AND acl.privilege_type = 'INSERT'
          LOOP
            grantee_name := quote_ident(pg_get_userbyid(target.grantee));
            EXECUTE format(
              'REVOKE UPDATE ON TABLE %I.account_invitations FROM %s',
              namespace, grantee_name
            );
            EXECUTE format(
              'GRANT UPDATE (accepted_at, expires_at, status, revoked_at, provisioning_attempts, last_attempt_at, failure_code, updated_at) ON TABLE %I.account_invitations TO %s',
              namespace, grantee_name
            );
            EXECUTE format(
              'REVOKE ALL ON FUNCTION %I.record_managed_invitation_provisioning(uuid, text, text, text, text) FROM %s',
              namespace, grantee_name
            );
            EXECUTE format(
              'REVOKE ALL ON FUNCTION %I.finalize_managed_invitation_activation(uuid, text, text, text, text) FROM %s',
              namespace, grantee_name
            );
            EXECUTE format(
              'REVOKE ALL ON TABLE %I.managed_activation_sessions FROM %s',
              namespace, grantee_name
            );
            EXECUTE format(
              'REVOKE ALL ON TABLE %I.managed_invitation_provisions FROM %s',
              namespace, grantee_name
            );
          END LOOP;
        END $migration$;
    """)


def downgrade() -> None:
    op.execute(
        "DROP FUNCTION IF EXISTS finalize_managed_invitation_activation(uuid, text, text, text, text)"
    )
    op.execute(
        "DROP FUNCTION IF EXISTS record_managed_invitation_provisioning(uuid, text, text, text, text)"
    )
    op.execute("DROP POLICY IF EXISTS invitation_issue ON account_invitations")
    op.execute(
        f"CREATE POLICY invitation_issue ON account_invitations FOR INSERT WITH CHECK ({TENANT})"
    )
    op.execute("DROP POLICY IF EXISTS invitation_redeem ON account_invitations")
    op.execute(
        f"CREATE POLICY invitation_redeem ON account_invitations FOR UPDATE "
        f"USING ({TOKEN} AND accepted_at IS NULL) WITH CHECK ({TOKEN} OR {TENANT})"
    )
    op.execute("DROP POLICY IF EXISTS invitation_read ON account_invitations")
    op.execute(
        f"CREATE POLICY invitation_read ON account_invitations FOR SELECT "
        f"USING ({TENANT} OR {TOKEN})"
    )
    op.drop_index(
        "ix_managed_activation_sessions_expires_at",
        table_name="managed_activation_sessions",
    )
    op.drop_table("managed_activation_sessions")
    op.execute("DROP POLICY IF EXISTS provision_write ON managed_invitation_provisions")
    op.execute("DROP POLICY IF EXISTS provision_read ON managed_invitation_provisions")
    op.execute("ALTER TABLE managed_invitation_provisions NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE managed_invitation_provisions DISABLE ROW LEVEL SECURITY")
    op.drop_table("managed_invitation_provisions")
    op.drop_index(
        "uq_account_invitations_external_user", table_name="account_invitations"
    )
    op.drop_index(
        "uq_account_invitations_active_tenant_email", table_name="account_invitations"
    )
    op.drop_constraint(
        "ck_account_invitation_status", "account_invitations", type_="check"
    )
    for col in (
        "updated_at",
        "failure_code",
        "last_attempt_at",
        "provisioning_attempts",
        "revoked_at",
        "activated_at",
        "status",
        "external_user_id",
        "issuer",
        "provider",
        "invited_by_user_id",
        "intended_role",
    ):
        op.drop_column("account_invitations", col)
