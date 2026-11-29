"""SQLAlchemy models for official classroom assessments and immutable published versions."""

from datetime import datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKeyConstraint,
    Index,
    Integer,
    Numeric,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from ..db import Base


class OfficialAssessment(Base):
    __tablename__ = "official_assessments"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "offering_id"],
            ["subject_offerings.tenant_id", "subject_offerings.id"],
            name="fk_official_assessments_offering",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "created_by_user_id"],
            ["memberships.tenant_id", "memberships.user_id"],
            name="fk_official_assessments_creator",
            ondelete="RESTRICT",
        ),
        CheckConstraint("kind IN ('quiz', 'examination')", name="ck_official_assessments_kind"),
        CheckConstraint("btrim(title) <> ''", name="ck_official_assessments_title"),
        CheckConstraint(
            "duration_minutes IS NULL OR duration_minutes > 0",
            name="ck_official_assessments_duration",
        ),
        CheckConstraint(
            "available_until IS NULL OR available_from IS NULL OR available_until > available_from",
            name="ck_official_assessments_schedule",
        ),
        CheckConstraint(
            "status IN ('draft', 'published', 'withdrawn')",
            name="ck_official_assessments_status",
        ),
        CheckConstraint("total_marks >= 0", name="ck_official_assessments_marks"),
        CheckConstraint(
            "latest_published_version >= 0",
            name="ck_official_assessments_version_num",
        ),
        Index(
            "ix_official_assessments_offering_updated",
            "tenant_id",
            "offering_id",
            "updated_at",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    id: Mapped[UUID] = mapped_column(primary_key=True)
    offering_id: Mapped[UUID] = mapped_column()
    created_by_user_id: Mapped[UUID] = mapped_column()
    kind: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    instructions: Mapped[str | None] = mapped_column(Text, default=None)
    duration_minutes: Mapped[int | None] = mapped_column(Integer, default=None)
    available_from: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    available_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    status: Mapped[str] = mapped_column(Text, server_default=text("'draft'"))
    draft_questions: Mapped[list[dict[str, object]]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb")
    )
    total_marks: Mapped[Decimal] = mapped_column(
        Numeric(8, 2), server_default=text("0")
    )
    latest_published_version: Mapped[int] = mapped_column(
        Integer, server_default=text("0")
    )
    published_version_id: Mapped[UUID | None] = mapped_column(default=None)
    published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    withdrawn_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    latest_result_version: Mapped[int] = mapped_column(
        Integer, server_default=text("0")
    )
    results_published_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class OfficialAssessmentVersion(Base):
    __tablename__ = "official_assessment_versions"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "assessment_id"],
            ["official_assessments.tenant_id", "official_assessments.id"],
            name="fk_official_assessment_versions_parent",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "published_by_user_id"],
            ["memberships.tenant_id", "memberships.user_id"],
            name="fk_official_assessment_versions_publisher",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id",
            "assessment_id",
            "version_number",
            name="uq_official_assessment_versions_num",
        ),
        CheckConstraint(
            "version_number > 0",
            name="ck_official_assessment_versions_num",
        ),
        Index(
            "ix_official_assessment_versions_assessment",
            "tenant_id",
            "assessment_id",
            "version_number",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    id: Mapped[UUID] = mapped_column(primary_key=True)
    assessment_id: Mapped[UUID] = mapped_column()
    offering_id: Mapped[UUID] = mapped_column()
    version_number: Mapped[int] = mapped_column(Integer)
    published_by_user_id: Mapped[UUID] = mapped_column()
    kind: Mapped[str] = mapped_column(Text)
    title: Mapped[str] = mapped_column(Text)
    instructions: Mapped[str | None] = mapped_column(Text, default=None)
    duration_minutes: Mapped[int | None] = mapped_column(Integer, default=None)
    available_from: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    available_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    total_marks: Mapped[Decimal] = mapped_column(Numeric(8, 2))
    questions_snapshot: Mapped[list[dict[str, object]]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class OfficialAssessmentAttempt(Base):
    __tablename__ = "official_assessment_attempts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "assessment_id"],
            ["official_assessments.tenant_id", "official_assessments.id"],
            name="fk_official_attempts_assessment",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "version_id"],
            ["official_assessment_versions.tenant_id", "official_assessment_versions.id"],
            name="fk_official_attempts_version",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "student_user_id"],
            ["memberships.tenant_id", "memberships.user_id"],
            name="fk_official_attempts_student",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id",
            "assessment_id",
            "student_user_id",
            name="uq_official_attempts_one_per_student",
        ),
        CheckConstraint(
            "status IN ('in_progress', 'submitted', 'expired')",
            name="ck_official_attempts_status",
        ),
        Index(
            "ix_official_attempts_student_assessment",
            "tenant_id",
            "student_user_id",
            "assessment_id",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    id: Mapped[UUID] = mapped_column(primary_key=True)
    assessment_id: Mapped[UUID] = mapped_column()
    version_id: Mapped[UUID] = mapped_column()
    offering_id: Mapped[UUID] = mapped_column()
    student_user_id: Mapped[UUID] = mapped_column()
    version_number: Mapped[int] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(Text, server_default=text("'in_progress'"))
    responses: Mapped[dict[str, dict[str, str | None]]] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb")
    )
    marked_for_review: Mapped[list[str]] = mapped_column(
        JSONB, server_default=text("'[]'::jsonb")
    )
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), default=None
    )
    last_saved_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class OfficialAttemptEvaluation(Base):
    __tablename__ = "official_attempt_evaluations"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "attempt_id"],
            ["official_assessment_attempts.tenant_id", "official_assessment_attempts.id"],
            name="fk_official_evals_attempt",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "assessment_id"],
            ["official_assessments.tenant_id", "official_assessments.id"],
            name="fk_official_evals_assessment",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id",
            "attempt_id",
            name="uq_official_evals_attempt",
        ),
        CheckConstraint(
            "evaluation_status IN ('pending', 'in_progress', 'completed')",
            name="ck_official_evals_status",
        ),
        CheckConstraint(
            "awarded_total_marks >= 0 AND max_total_marks >= 0",
            name="ck_official_evals_marks",
        ),
        Index(
            "ix_official_evals_assessment",
            "tenant_id",
            "assessment_id",
            "student_user_id",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    id: Mapped[UUID] = mapped_column(primary_key=True)
    attempt_id: Mapped[UUID] = mapped_column()
    assessment_id: Mapped[UUID] = mapped_column()
    offering_id: Mapped[UUID] = mapped_column()
    student_user_id: Mapped[UUID] = mapped_column()
    evaluated_by_user_id: Mapped[UUID | None] = mapped_column(default=None)
    question_evaluations: Mapped[dict[str, dict[str, object]]] = mapped_column(
        JSONB, server_default=text("'{}'::jsonb")
    )
    overall_feedback: Mapped[str | None] = mapped_column(Text, default=None)
    awarded_total_marks: Mapped[Decimal] = mapped_column(
        Numeric(8, 2), server_default=text("0")
    )
    max_total_marks: Mapped[Decimal] = mapped_column(
        Numeric(8, 2), server_default=text("0")
    )
    evaluation_status: Mapped[str] = mapped_column(
        Text, server_default=text("'pending'")
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class OfficialAssessmentResultPublication(Base):
    __tablename__ = "official_assessment_result_publications"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "assessment_id"],
            ["official_assessments.tenant_id", "official_assessments.id"],
            name="fk_official_result_pubs_assessment",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "published_by_user_id"],
            ["memberships.tenant_id", "memberships.user_id"],
            name="fk_official_result_pubs_actor",
            ondelete="RESTRICT",
        ),
        UniqueConstraint(
            "tenant_id",
            "assessment_id",
            "version_number",
            name="uq_official_result_pubs_version",
        ),
        CheckConstraint(
            "version_number > 0",
            name="ck_official_result_pubs_version",
        ),
        Index(
            "ix_official_result_pubs_assessment",
            "tenant_id",
            "assessment_id",
            "version_number",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    id: Mapped[UUID] = mapped_column(primary_key=True)
    assessment_id: Mapped[UUID] = mapped_column()
    offering_id: Mapped[UUID] = mapped_column()
    version_number: Mapped[int] = mapped_column(Integer)
    published_by_user_id: Mapped[UUID] = mapped_column()
    correction_reason: Mapped[str | None] = mapped_column(Text, default=None)
    results_snapshot: Mapped[dict[str, dict[str, object]]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )


class OfficialEvaluationAuditLog(Base):
    __tablename__ = "official_evaluation_audit_logs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "assessment_id"],
            ["official_assessments.tenant_id", "official_assessments.id"],
            name="fk_official_eval_audit_assessment",
            ondelete="RESTRICT",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "actor_user_id"],
            ["memberships.tenant_id", "memberships.user_id"],
            name="fk_official_eval_audit_actor",
            ondelete="RESTRICT",
        ),
        Index(
            "ix_official_eval_audit_assessment",
            "tenant_id",
            "assessment_id",
            "created_at",
        ),
    )

    tenant_id: Mapped[UUID] = mapped_column(primary_key=True)
    id: Mapped[UUID] = mapped_column(primary_key=True)
    assessment_id: Mapped[UUID] = mapped_column()
    attempt_id: Mapped[UUID | None] = mapped_column(default=None)
    actor_user_id: Mapped[UUID] = mapped_column()
    action: Mapped[str] = mapped_column(Text)
    reason: Mapped[str | None] = mapped_column(Text, default=None)
    previous_total_marks: Mapped[Decimal | None] = mapped_column(
        Numeric(8, 2), default=None
    )
    new_total_marks: Mapped[Decimal | None] = mapped_column(
        Numeric(8, 2), default=None
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now()
    )
