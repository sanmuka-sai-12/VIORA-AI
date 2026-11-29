"""Add official_assessments and official_assessment_versions tables."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0022_official_assessments"
down_revision = "0021_pl_origin_source_id"
branch_labels = None
depends_on = None

PREDICATE = "tenant_id = NULLIF(current_setting('viora.tenant_id', true), '')::uuid"


def upgrade() -> None:
    op.create_table(
        "official_assessments",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("offering_id", sa.Uuid(), nullable=False),
        sa.Column("created_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("instructions", sa.Text(), nullable=True),
        sa.Column("duration_minutes", sa.Integer(), nullable=True),
        sa.Column("available_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("available_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "status",
            sa.Text(),
            server_default=sa.text("'draft'"),
            nullable=False,
        ),
        sa.Column(
            "draft_questions",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "total_marks",
            sa.Numeric(8, 2),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column(
            "latest_published_version",
            sa.Integer(),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("published_version_id", sa.Uuid(), nullable=True),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("withdrawn_at", sa.DateTime(timezone=True), nullable=True),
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
            ["tenant_id", "offering_id"],
            ["subject_offerings.tenant_id", "subject_offerings.id"],
            ondelete="RESTRICT",
            name="fk_official_assessments_offering",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "created_by_user_id"],
            ["memberships.tenant_id", "memberships.user_id"],
            ondelete="RESTRICT",
            name="fk_official_assessments_creator",
        ),
        sa.CheckConstraint(
            "kind IN ('quiz', 'examination')",
            name="ck_official_assessments_kind",
        ),
        sa.CheckConstraint(
            "btrim(title) <> ''",
            name="ck_official_assessments_title",
        ),
        sa.CheckConstraint(
            "duration_minutes IS NULL OR duration_minutes > 0",
            name="ck_official_assessments_duration",
        ),
        sa.CheckConstraint(
            "available_until IS NULL OR available_from IS NULL OR available_until > available_from",
            name="ck_official_assessments_schedule",
        ),
        sa.CheckConstraint(
            "status IN ('draft', 'published', 'withdrawn')",
            name="ck_official_assessments_status",
        ),
        sa.CheckConstraint(
            "total_marks >= 0",
            name="ck_official_assessments_marks",
        ),
        sa.CheckConstraint(
            "latest_published_version >= 0",
            name="ck_official_assessments_version_num",
        ),
    )
    op.create_index(
        "ix_official_assessments_offering_updated",
        "official_assessments",
        ["tenant_id", "offering_id", "updated_at"],
    )
    op.execute("ALTER TABLE official_assessments ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE official_assessments FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON official_assessments USING ({PREDICATE}) WITH CHECK ({PREDICATE})"
    )

    op.create_table(
        "official_assessment_versions",
        sa.Column("tenant_id", sa.Uuid(), primary_key=True),
        sa.Column("id", sa.Uuid(), primary_key=True),
        sa.Column("assessment_id", sa.Uuid(), nullable=False),
        sa.Column("offering_id", sa.Uuid(), nullable=False),
        sa.Column("version_number", sa.Integer(), nullable=False),
        sa.Column("published_by_user_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.Text(), nullable=False),
        sa.Column("title", sa.Text(), nullable=False),
        sa.Column("instructions", sa.Text(), nullable=True),
        sa.Column("duration_minutes", sa.Integer(), nullable=True),
        sa.Column("available_from", sa.DateTime(timezone=True), nullable=True),
        sa.Column("available_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("total_marks", sa.Numeric(8, 2), nullable=False),
        sa.Column(
            "questions_snapshot",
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
            name="fk_official_assessment_versions_parent",
        ),
        sa.ForeignKeyConstraint(
            ["tenant_id", "published_by_user_id"],
            ["memberships.tenant_id", "memberships.user_id"],
            ondelete="RESTRICT",
            name="fk_official_assessment_versions_publisher",
        ),
        sa.UniqueConstraint(
            "tenant_id",
            "assessment_id",
            "version_number",
            name="uq_official_assessment_versions_num",
        ),
        sa.CheckConstraint(
            "version_number > 0",
            name="ck_official_assessment_versions_num",
        ),
    )
    op.create_index(
        "ix_official_assessment_versions_assessment",
        "official_assessment_versions",
        ["tenant_id", "assessment_id", "version_number"],
    )
    op.execute("ALTER TABLE official_assessment_versions ENABLE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE official_assessment_versions FORCE ROW LEVEL SECURITY")
    op.execute(
        f"CREATE POLICY tenant_isolation ON official_assessment_versions USING ({PREDICATE}) WITH CHECK ({PREDICATE})"
    )


def downgrade() -> None:
    op.execute("DROP POLICY tenant_isolation ON official_assessment_versions")
    op.execute("ALTER TABLE official_assessment_versions NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE official_assessment_versions DISABLE ROW LEVEL SECURITY")
    op.drop_table("official_assessment_versions")

    op.execute("DROP POLICY tenant_isolation ON official_assessments")
    op.execute("ALTER TABLE official_assessments NO FORCE ROW LEVEL SECURITY")
    op.execute("ALTER TABLE official_assessments DISABLE ROW LEVEL SECURITY")
    op.drop_table("official_assessments")
