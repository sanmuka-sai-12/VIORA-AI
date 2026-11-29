"""Add official_attempt_evaluations, result publications, and audit logs for R5.3."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0024_evaluations_results"
down_revision = "0023_assessment_attempts"
branch_labels = None
depends_on = None

PREDICATE = "tenant_id = NULLIF(current_setting('viora.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.add_column(
        "official_assessments",
        sa.Column(
            "latest_result_version",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
    )
    op.add_column(
        "official_assessments",
        sa.Column("results_published_at", sa.DateTime(timezone=True), nullable=True),
    )

    op.create_table(
        "official_attempt_evaluations",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("attempt_id", sa.Uuid(), nullable=False),
        sa.Column("assessment_id", sa.Uuid(), nullable=False),
        sa.Column("offering_id", sa.Uuid(), nullable=False),
        sa.Column("student_user_id", sa.Uuid(), nullable=False),
        sa.Column("evaluated_by_user_id", sa.Uuid(), nullable=True),
        sa.Column(
            "question_evaluations",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("overall_feedback", sa.Text(), nullable=True),
        sa.Column(
            "awarded_total_marks",
            sa.Numeric(8, 2),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "max_total_marks",
            sa.Numeric(8, 2),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "evaluation_status",
            sa.Text(),
            server_default=sa.text("'pending'"),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "attempt_id"],
            ["official_assessment_attempts.tenant_id", "official_assessment_attempts.id"],
            ondelete="RESTRICT",
            name="fk_official_evals_attempt",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "assessment_id"],
            ["official_assessments.tenant_id", "official_assessments.id"],
            ondelete="RESTRICT",
            name="fk_official_evals_assessment",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "attempt_id",
            name="uq_official_evals_attempt",
        ),
        sa.CheckConstraint(
            "evaluation_status IN ('pending', 'in_progress', 'completed')",
            name="ck_official_evals_status",
        ),
        sa.CheckConstraint(
            "awarded_total_marks >= 0 AND max_total_marks >= 0",
            name="ck_official_evals_marks",
        ),
    )
    op.create_index(
        "ix_official_evals_assessment",
        "official_attempt_evaluations",
        ["tenant_id", "assessment_id", "student_user_id"],
    )
    op.execute("ALTER TABLE official_attempt_evaluations ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE official_attempt_evaluations FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON official_attempt_evaluations USING ({PREDICATE}) WITH CHECK ({PREDICATE})"
    )

    op.create_table(
        "official_assessment_result_publications",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("assessment_id", sa.Uuid(), nullable=False),
        sa.Column("offering_id", sa.Uuid(), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("published_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("correction_reason", sa.Text(), nullable=True),
        sa.Column(
            "results_snapshot",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
        ),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "assessment_id"],
            ["official_assessments.tenant_id", "official_assessments.id"],
            ondelete="RESTRICT",
            name="fk_official_result_pubs_assessment",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "published_by_user_id"],
            ["memberships.tenant_id", "memberships.user_id"],
            ondelete="RESTRICT",
            name="fk_official_result_pubs_actor",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "assessment_id",
            "version_number",
            name="uq_official_result_pubs_version",
        ),
        sa.CheckConstraint(
            "version_number > 0",
            name="ck_official_result_pubs_version",
        ),
    )
    op.create_index(
        "ix_official_result_pubs_assessment",
        "official_assessment_result_publications",
        ["tenant_id", "assessment_id", "version_number"],
    )
    op.execute(
        "ALTER TABLE official_assessment_result_publications ENABLE ROW LEVEL SECURITY"
    )
    op.execute(
        "ALTER TABLE official_assessment_result_publications FORCE ROW LEVEL SECURITY"
    )
    op.execute(
        f"CREATE POLICY tenant_isolation ON official_assessment_result_publications USING ({PREDICATE}) WITH CHECK ({PREDICATE})"
    )

    op.create_table(
        "official_evaluation_audit_logs",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("assessment_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_id", sa.Uuid(), nullable=True),
        sa.Column("actor_user_id", sa.Uuid(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=True),
        sa.Column("previous_total_marks", sa.Numeric(8, 2), nullable=True),
        sa.Column("new_total_marks", sa.Numeric(8, 2), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.func.now(),
            nullable=False,
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "assessment_id"],
            ["official_assessments.tenant_id", "official_assessments.id"],
            ondelete="RESTRICT",
            name="fk_official_eval_audit_assessment",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "actor_user_id"],
            ["memberships.tenant_id", "memberships.user_id"],
            ondelete="RESTRICT",
            name="fk_official_eval_audit_actor",
        ),
    )
    op.create_index(
        "ix_official_eval_audit_assessment",
        "official_evaluation_audit_logs",
        ["tenant_id", "assessment_id", "created_at"],
    )
    op.execute("ALTER TABLE official_evaluation_audit_logs ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE official_evaluation_audit_logs FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON official_evaluation_audit_logs USING ({PREDICATE}) WITH CHECK ({PREDICATE})"
    )


def downgrade() -> None:
    op.execute("DROP POLICY tenant_isolation ON official_evaluation_audit_logs")
    op.execute(
        "ALTER TABLE official_evaluation_audit_logs NO FORCE ROW LEVEL SECURITY"
    )
    op.execute("ALTER TABLE official_evaluation_audit_logs DISABLE ROW LEVEL SECURITY")
    op.drop_table("official_evaluation_audit_logs")

    op.execute(
        "DROP POLICY tenant_isolation ON official_assessment_result_publications"
    )
    op.execute(
        "ALTER TABLE official_assessment_result_publications NO FORCE ROW LEVEL SECURITY"
    )
    op.execute(
        "ALTER TABLE official_assessment_result_publications DISABLE ROW LEVEL SECURITY"
    )
    op.drop_table("official_assessment_result_publications")

    op.execute("DROP POLICY tenant_isolation ON official_attempt_evaluations")
    op.execute(
        "ALTER TABLE official_attempt_evaluations NO FORCE ROW LEVEL SECURITY"
    )
    op.execute("ALTER TABLE official_attempt_evaluations DISABLE ROW LEVEL SECURITY")
    op.drop_table("official_attempt_evaluations")

    op.drop_column("official_assessments", "results_published_at")
    op.drop_column("official_assessments", "latest_result_version")

