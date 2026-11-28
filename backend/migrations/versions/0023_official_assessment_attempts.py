"""Add official_assessment_attempts table for R5.2 student attempts."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0023_assessment_attempts"
down_revision = "0022_official_assessments"
branch_labels = None
depends_on = None

PREDICATE = "tenant_id = NULLIF(current_setting('viora.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "official_assessment_attempts",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("assessment_id", sa.Uuid(), nullable=False),
        sa.Column("version_id", sa.Uuid(), nullable=False),
        sa.Column("offering_id", sa.Uuid(), nullable=False),
        sa.Column("student_user_id", sa.Uuid(), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column(
            "status",
            sa.Text(),
            server_default=sa.text("'in_progress'"),
            nullable=False,
        ),
        sa.Column(
            "responses",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "marked_for_review",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("submitted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_saved_at", sa.DateTime(timezone=True), nullable=False),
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
            ["tenant_id", "assessment_id"],
            ["official_assessments.tenant_id", "official_assessments.id"],
            ondelete="RESTRICT",
            name="fk_official_attempts_assessment",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "version_id"],
            ["official_assessment_versions.tenant_id", "official_assessment_versions.id"],
            ondelete="RESTRICT",
            name="fk_official_attempts_version",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "student_user_id"],
            ["memberships.tenant_id", "memberships.user_id"],
            ondelete="RESTRICT",
            name="fk_official_attempts_student",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "assessment_id",
            "student_user_id",
            name="uq_official_attempts_one_per_student",
        ),
        sa.CheckConstraint(
            "status IN ('in_progress', 'submitted', 'expired')",
            name="ck_official_attempts_status",
        ),
    )
    op.create_index(
        "ix_official_attempts_student_assessment",
        "official_assessment_attempts",
        ["tenant_id", "student_user_id", "assessment_id"],
    )
    op.execute("ALTER TABLE official_assessment_attempts ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE official_assessment_attempts FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON official_assessment_attempts USING ({PREDICATE}) WITH CHECK ({PREDICATE})"
    )


def downgrade() -> None:
    op.execute("DROP POLICY tenant_isolation ON official_assessment_attempts")
    op.execute("ALTER TABLE official_assessment_attempts NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE official_assessment_attempts DISABLE ROW LEVEL SECURITY")
    op.drop_table("official_assessment_attempts")
