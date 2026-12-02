"""Exercise assessment policies without connecting to any application database."""

from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import MagicMock
from uuid import UUID

import pytest
from sqlalchemy.orm import Session
from viora.assessments import repository as assessment_repository
from viora.assessments.models import (
    OfficialAssessment,
    OfficialAssessmentAttempt,
    OfficialAssessmentResultPublication,
    OfficialAssessmentVersion,
)
from viora.assessments.repository import SqlAssessmentRepository
from viora.assessments.schemas import (
    OfficialAttemptSaveRequest,
    ResultPublishRequest,
    StudentQuestionResponse,
)
from viora.contracts import TenantContext
from viora.institution import public as institution
from viora.security import AccessError

NOW = datetime(2026, 11, 30, tzinfo=UTC)
TENANT, STUDENT, ABSENT, OFFERING, ASSESSMENT, VERSION = [
    UUID(int=i) for i in range(1, 7)
]
CONTEXT = TenantContext(
    tenant_id=TENANT, actor_id=STUDENT, roles=frozenset({"student"})
)


@pytest.fixture
def repo(monkeypatch: pytest.MonkeyPatch) -> SqlAssessmentRepository:
    """Mock only persistence and institution lookups; run real report/policy code."""
    repository = SqlAssessmentRepository(MagicMock(spec=Session))
    monkeypatch.setattr(
        institution, "offering_metadata", lambda *_: ("Offering", "Subject", "Section")
    )
    monkeypatch.setattr(
        institution,
        "offering_enrolled_students",
        lambda *_: [
            (STUDENT, "Present", "1"),
            (ABSENT, "Absent", "2"),
        ],
    )
    monkeypatch.setattr(
        institution,
        "section_offerings_metadata",
        lambda *_: (
            "Section",
            [(OFFERING, "Offering", "Subject")],
        ),
    )
    monkeypatch.setattr(
        institution,
        "student_enrolled_offerings_metadata",
        lambda *_: [
            (OFFERING, "Offering", "Subject", "Section"),
        ],
    )
    return repository


def assessment() -> OfficialAssessment:
    return OfficialAssessment(
        tenant_id=TENANT,
        id=ASSESSMENT,
        offering_id=OFFERING,
        title="Assessment",
        kind="quiz",
        status="published",
        total_marks=Decimal(999),
        published_version_id=VERSION,
        available_until=NOW - timedelta(days=1),
        latest_result_version=1,
    )


def publication() -> OfficialAssessmentResultPublication:
    return OfficialAssessmentResultPublication(
        tenant_id=TENANT,
        id=UUID(int=7),
        assessment_id=ASSESSMENT,
        offering_id=OFFERING,
        version_number=1,
        created_at=NOW,
        results_snapshot={
            str(STUDENT): {"awarded_total_marks": 8, "max_total_marks": 10}
        },
    )


def test_class_denominator_uses_result_snapshot(
    repo: SqlAssessmentRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    draft, result = assessment(), publication()
    monkeypatch.setattr(
        repo, "_latest_publications_for_offerings", lambda *_: [(draft, result)]
    )
    report = repo.get_class_performance(CONTEXT, UUID(int=8))
    present = next(row for row in report.rankings if row.student_user_id == STUDENT)
    assert present.total_max_marks == 10
    assert present.overall_percentage == 80


def test_absent_trend_uses_result_snapshot(
    repo: SqlAssessmentRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        repo,
        "_latest_publications_for_offerings",
        lambda *_: [(assessment(), publication())],
    )
    report = repo.get_student_personal_performance(
        CONTEXT.model_copy(update={"actor_id": ABSENT})
    )
    assert report.trends[0].max_marks == 10
    assert report.total_max_marks == 10


def test_subject_denominator_survives_original_participant_leaving(
    repo: SqlAssessmentRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        repo,
        "_latest_publications_for_offerings",
        lambda *_: [(assessment(), publication())],
    )
    monkeypatch.setattr(
        institution, "offering_enrolled_students", lambda *_: [(ABSENT, "Absent", "2")]
    )
    report = repo.get_subject_performance(CONTEXT, OFFERING)
    assert report.assessments[0].max_marks == 10
    assert report.rankings[0].total_max_marks == 10


def test_mixed_attempt_versions_keep_each_students_denominator(
    repo: SqlAssessmentRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = publication()
    result.results_snapshot[str(ABSENT)] = {
        "awarded_total_marks": 10,
        "max_total_marks": 20,
    }
    monkeypatch.setattr(
        repo, "_latest_publications_for_offerings", lambda *_: [(assessment(), result)]
    )
    for report in (
        repo.get_subject_performance(CONTEXT, OFFERING),
        repo.get_class_performance(CONTEXT, UUID(int=8)),
    ):
        rows = {row.student_user_id: row for row in report.rankings}
        assert rows[STUDENT].total_max_marks == 10
        assert rows[ABSENT].total_max_marks == 20
        assert rows[STUDENT].rank == 1
        assert rows[ABSENT].rank == 2


@pytest.mark.parametrize(
    "published_deadline,expected",
    [
        (NOW + timedelta(hours=1), False),
        (None, False),
        (NOW, True),
        (NOW - timedelta(hours=1), True),
    ],
)
def test_result_closure_uses_published_deadline(
    repo: SqlAssessmentRepository,
    monkeypatch: pytest.MonkeyPatch,
    published_deadline: datetime | None,
    expected: bool,
) -> None:
    version = OfficialAssessmentVersion(available_until=published_deadline)
    monkeypatch.setattr(repo, "_require_version", lambda *_: version)
    assert repo._is_closed_for_results(assessment(), NOW) is expected


def test_publish_rejects_past_draft_deadline_with_open_published_window(
    repo: SqlAssessmentRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    draft = assessment()
    draft.latest_result_version = 0
    monkeypatch.setattr(repo, "_require_assessment", lambda *_: draft)
    monkeypatch.setattr(
        repo,
        "_require_version",
        lambda *_: OfficialAssessmentVersion(
            available_until=datetime.now(UTC) + timedelta(days=1)
        ),
    )
    monkeypatch.setattr(
        repo, "_finalize_expired_attempts_for_assessment", lambda *_: None
    )
    with pytest.raises(AccessError) as error:
        repo.publish_results(CONTEXT, ASSESSMENT, ResultPublishRequest())
    assert error.value.code == "assessment_still_open"


def test_withdrawn_assessment_remains_closed(repo: SqlAssessmentRepository) -> None:
    draft = assessment()
    draft.status = "withdrawn"
    assert repo._is_closed_for_results(draft, NOW)


def test_dashboard_reports_published_not_draft_deadline(
    repo: SqlAssessmentRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    session = MagicMock(spec=Session)
    session.scalars.return_value.all.return_value = []
    repo.session = session
    deadline = datetime.now(UTC) + timedelta(days=1)
    monkeypatch.setattr(repo, "_require_assessment", lambda *_: assessment())
    monkeypatch.setattr(
        repo,
        "_require_version",
        lambda *_: OfficialAssessmentVersion(available_until=deadline),
    )
    monkeypatch.setattr(institution, "student_labels_for_users", lambda *_: {})
    report = repo.get_evaluation_dashboard(CONTEXT, ASSESSMENT)
    assert report.available_until == deadline
    assert not report.is_closed_for_results
    assert not report.can_publish_results


def test_draft_deadline_cannot_extend_published_result_window(
    repo: SqlAssessmentRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    draft = assessment()
    draft.available_until = NOW + timedelta(days=1)
    monkeypatch.setattr(
        repo,
        "_require_version",
        lambda *_: OfficialAssessmentVersion(available_until=NOW),
    )
    assert repo._is_closed_for_results(draft, NOW)


def test_withdrawal_does_not_bypass_in_progress_attempt_gate(
    repo: SqlAssessmentRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    draft = assessment()
    draft.status = "withdrawn"
    draft.latest_result_version = 0
    session = MagicMock(spec=Session)
    session.scalars.return_value.all.return_value = [
        OfficialAssessmentAttempt(status="in_progress")
    ]
    repo.session = session
    monkeypatch.setattr(repo, "_require_assessment", lambda *_: draft)
    monkeypatch.setattr(
        repo, "_finalize_expired_attempts_for_assessment", lambda *_: None
    )
    with pytest.raises(AccessError) as error:
        repo.publish_results(CONTEXT, ASSESSMENT, ResultPublishRequest())
    assert error.value.code == "evaluation_incomplete"
    session.add.assert_not_called()


def test_save_before_expiry_persists_responses_and_expiry_preserves_them(
    repo: SqlAssessmentRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = NOW
    clock = MagicMock(wraps=datetime)
    clock.now.return_value = now
    monkeypatch.setattr(assessment_repository, "datetime", clock)
    deadline = now + timedelta(milliseconds=900)
    attempt = OfficialAssessmentAttempt(
        id=UUID(int=9),
        tenant_id=TENANT,
        assessment_id=ASSESSMENT,
        offering_id=OFFERING,
        version_id=VERSION,
        version_number=1,
        status="in_progress",
        expires_at=deadline,
        started_at=now,
        last_saved_at=now,
        responses={},
        marked_for_review=[],
    )
    version = OfficialAssessmentVersion(
        kind="quiz",
        title="Quiz",
        total_marks=Decimal(10),
        questions_snapshot=[
            {
                "question_id": "q1",
                "order_index": 0,
                "question_type": "short_answer",
                "prompt": "Explain",
                "marks": 10,
            }
        ],
    )
    monkeypatch.setattr(repo, "_require_attempt", lambda *_: attempt)
    monkeypatch.setattr(repo, "_require_assessment", lambda *_: assessment())
    monkeypatch.setattr(repo, "_require_version", lambda *_: version)
    saved = repo.save_attempt_responses(
        CONTEXT,
        attempt.id,
        OfficialAttemptSaveRequest(
            responses={"q1": StudentQuestionResponse(text_response="Final answer")},
            marked_for_review=["q1"],
        ),
    )
    assert saved.responses["q1"].text_response == "Final answer"
    assert saved.remaining_seconds == 1
    expired = repo._attempt_dto(attempt, version, deadline)
    assert expired.status == "expired"
    assert expired.responses == saved.responses
    assert expired.marked_for_review == ("q1",)


def test_expiry_boundary_rejects_answer_mutation(
    repo: SqlAssessmentRepository, monkeypatch: pytest.MonkeyPatch
) -> None:
    attempt = OfficialAssessmentAttempt(
        assessment_id=ASSESSMENT,
        version_id=VERSION,
        status="in_progress",
        expires_at=NOW,
    )
    monkeypatch.setattr(repo, "_require_attempt", lambda *_: attempt)
    monkeypatch.setattr(repo, "_require_assessment", lambda *_: assessment())
    monkeypatch.setattr(
        repo, "_require_version", lambda *_: OfficialAssessmentVersion()
    )
    with pytest.raises(AccessError) as error:
        repo._validate_mutable_attempt(CONTEXT, UUID(int=9), NOW)
    assert error.value.code == "attempt_expired"
