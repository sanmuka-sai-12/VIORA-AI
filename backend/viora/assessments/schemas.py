"""Pydantic contracts for official classroom quizzes and examinations."""

from datetime import datetime
from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

AssessmentKind = Literal["quiz", "examination"]
AssessmentStatus = Literal["draft", "published", "withdrawn"]
AssessmentQuestionType = Literal["mcq", "short_answer", "descriptive"]


class AssessmentAccessInfo(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    assessment_id: UUID
    offering_id: UUID
    status: AssessmentStatus


class McqOptionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    option_id: str = Field(min_length=1, max_length=64)
    text: str = Field(min_length=1, max_length=1000)


class AssessmentQuestionInput(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    question_id: str = Field(min_length=1, max_length=64)
    order_index: int = Field(ge=0, le=500)
    question_type: AssessmentQuestionType
    prompt: str = Field(min_length=1, max_length=6000)
    marks: float = Field(gt=0, le=1000)
    options: tuple[McqOptionInput, ...] = ()
    correct_option_id: str | None = Field(default=None, max_length=64)
    answer_key: str | None = Field(default=None, max_length=6000)
    explanation: str | None = Field(default=None, max_length=4000)

    @model_validator(mode="after")
    def validate_question_structure(self) -> "AssessmentQuestionInput":
        if self.question_type == "mcq":
            if len(self.options) < 2:
                raise ValueError("MCQ questions must have at least 2 options")
            option_ids = [opt.option_id for opt in self.options]
            if len(set(option_ids)) != len(option_ids):
                raise ValueError("MCQ option IDs must be unique")
            if not self.correct_option_id or self.correct_option_id not in option_ids:
                raise ValueError("MCQ must specify a valid correct_option_id from options")
        return self


class AssessmentQuestionStudentView(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    question_id: str
    order_index: int
    question_type: AssessmentQuestionType
    prompt: str
    marks: float
    options: tuple[McqOptionInput, ...] = ()


class OfficialAssessmentCreateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: AssessmentKind
    title: str = Field(min_length=1, max_length=250)
    instructions: str | None = Field(default=None, max_length=6000)
    duration_minutes: int | None = Field(default=None, gt=0, le=600)
    available_from: datetime | None = None
    available_until: datetime | None = None
    questions: tuple[AssessmentQuestionInput, ...] = ()

    @model_validator(mode="after")
    def validate_schedule(self) -> "OfficialAssessmentCreateRequest":
        if (
            self.available_from is not None
            and self.available_until is not None
            and self.available_until <= self.available_from
        ):
            raise ValueError("available_until must be after available_from")
        return self


class OfficialAssessmentUpdateRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    kind: AssessmentKind | None = None
    title: str | None = Field(default=None, min_length=1, max_length=250)
    instructions: str | None = Field(default=None, max_length=6000)
    duration_minutes: int | None = Field(default=None, gt=0, le=600)
    available_from: datetime | None = None
    available_until: datetime | None = None
    questions: tuple[AssessmentQuestionInput, ...] | None = None

    @model_validator(mode="after")
    def validate_schedule(self) -> "OfficialAssessmentUpdateRequest":
        if (
            self.available_from is not None
            and self.available_until is not None
            and self.available_until <= self.available_from
        ):
            raise ValueError("available_until must be after available_from")
        return self


class OfficialAssessmentVersionSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    version_id: UUID
    version_number: int
    published_by_user_id: UUID
    kind: AssessmentKind
    title: str
    instructions: str | None = None
    duration_minutes: int | None = None
    available_from: datetime | None = None
    available_until: datetime | None = None
    total_marks: float
    question_count: int
    created_at: datetime


class OfficialAssessmentSummary(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    offering_id: UUID
    kind: AssessmentKind
    title: str
    instructions: str | None = None
    duration_minutes: int | None = None
    available_from: datetime | None = None
    available_until: datetime | None = None
    status: AssessmentStatus
    total_marks: float
    question_count: int
    latest_published_version: int
    published_at: datetime | None = None
    withdrawn_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class OfficialAssessmentDetail(BaseModel):
    """Returned to teachers (with answer keys) or students (without answer keys, published only)."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    id: UUID
    offering_id: UUID
    kind: AssessmentKind
    title: str
    instructions: str | None = None
    duration_minutes: int | None = None
    available_from: datetime | None = None
    available_until: datetime | None = None
    status: AssessmentStatus
    total_marks: float
    latest_published_version: int
    published_version_id: UUID | None = None
    published_at: datetime | None = None
    withdrawn_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    draft_questions: tuple[AssessmentQuestionInput, ...] = ()
    published_questions: tuple[AssessmentQuestionStudentView | AssessmentQuestionInput, ...] = ()
    versions: tuple[OfficialAssessmentVersionSummary, ...] = ()


class OfficialAssessmentListResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    items: tuple[OfficialAssessmentSummary, ...] = ()


AttemptStatus = Literal["in_progress", "submitted", "expired"]


class AttemptAccessInfo(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    attempt_id: UUID
    assessment_id: UUID
    offering_id: UUID
    student_user_id: UUID
    status: AttemptStatus


class StudentQuestionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    selected_option_id: str | None = Field(default=None, max_length=64)
    text_response: str | None = Field(default=None, max_length=20000)


class OfficialAttemptSaveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    responses: dict[str, StudentQuestionResponse] = Field(default_factory=dict)
    marked_for_review: tuple[str, ...] = ()


class OfficialAttemptSubmitRequest(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    responses: dict[str, StudentQuestionResponse] | None = None
    marked_for_review: tuple[str, ...] | None = None


class OfficialAttemptDetail(BaseModel):
    """Student-safe attempt view; never exposes answer keys or unofficial results."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    attempt_id: UUID
    assessment_id: UUID
    version_id: UUID
    version_number: int
    offering_id: UUID
    kind: AssessmentKind
    title: str
    instructions: str | None = None
    duration_minutes: int | None = None
    available_from: datetime | None = None
    available_until: datetime | None = None
    total_marks: float
    status: AttemptStatus
    started_at: datetime
    expires_at: datetime | None = None
    server_now: datetime
    remaining_seconds: int | None = None
    submitted_at: datetime | None = None
    last_saved_at: datetime
    questions: tuple[AssessmentQuestionStudentView, ...] = ()
    responses: dict[str, StudentQuestionResponse] = Field(default_factory=dict)
    marked_for_review: tuple[str, ...] = ()
