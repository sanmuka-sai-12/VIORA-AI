"""Administrative provisioning; never invoke from an HTTP process or request."""

from sqlalchemy import Connection, text

TENANT_TABLES = (
    "institutions",
    "memberships",
    "role_grants",
    "campuses",
    "departments",
    "programmes",
    "academic_years",
    "semesters",
    "sections",
    "subjects",
    "subject_offerings",
    "teacher_assignments",
    "student_enrolments",
    "department_heads",
    "class_coordinators",
    "guardian_links",
    "sources",
    "offering_source_policies",
    "source_idempotency",
    "workflow_jobs",
    "extraction_cache",
    "page_ocr_cache",
    "concept_extraction_cache",
    "knowledge_publications",
    "knowledge_index_chunks",
    "lesson_blueprint_publications",
    "personal_learning_materials",
    "personal_learning_sessions",
    "personal_learning_messages",
    "personal_learning_study_resources",
    "student_profiles",
    "faculty_profiles",
    "classroom_announcements",
    "official_assessments",
    "official_assessment_attempts",
    "official_attempt_evaluations",
)

APPEND_ONLY_TENANT_TABLES = (
    "source_versions",
    "derived_extractions",
    "concept_extractions",
    "knowledge_reviews",
    "lesson_blueprints",
    "official_assessment_versions",
    "official_assessment_result_publications",
    "official_evaluation_audit_logs",
)


def grant_application_privileges(
    connection: Connection, role: str, schema: str = "public"
) -> None:
    """Grant explicit DML only to an already provisioned unprivileged login role."""
    safe = connection.scalar(
        text(
            "SELECT NOT (rolsuper OR rolbypassrls OR rolcreaterole OR rolcreatedb OR rolreplication) FROM pg_roles WHERE rolname=:role"
        ),
        {"role": role},
    )
    if safe is not True:
        raise ValueError(
            "Provision a non-owner NOSUPERUSER NOBYPASSRLS NOCREATEROLE NOCREATEDB role first"
        )
    quote = connection.dialect.identifier_preparer.quote
    grantee, namespace = quote(role), quote(schema)
    connection.execute(text(f"GRANT USAGE ON SCHEMA {namespace} TO {grantee}"))
    # PostgreSQL requires UPDATE privilege on at least one column for auth's FOR UPDATE.
    # Grant only display_name, never status or user_id; authentication algorithms stay unchanged.
    connection.execute(
        text(f"GRANT UPDATE (display_name) ON TABLE {namespace}.users TO {grantee}")
    )
    grants = {
        "SELECT, INSERT": (
            "users",
            *APPEND_ONLY_TENANT_TABLES,
            "security_events",
        ),
        "SELECT, INSERT, UPDATE": ("password_credentials",),
        "SELECT, INSERT, UPDATE, DELETE": (
            *TENANT_TABLES,
            "auth_sessions",
            "refresh_tokens",
            "auth_rate_limits",
        ),
    }
    for permissions, tables in grants.items():
        for table in tables:
            connection.execute(
                text(
                    f"GRANT {permissions} ON TABLE {namespace}.{quote(table)} TO {grantee}"
                )
            )
    connection.execute(
        text(f"REVOKE ALL ON TABLE {namespace}.account_invitations FROM {grantee}")
    )
    connection.execute(
        text(
            f"GRANT SELECT, INSERT ON TABLE {namespace}.account_invitations TO {grantee}"
        )
    )
    connection.execute(
        text(
            f"GRANT UPDATE (accepted_at) ON TABLE {namespace}.account_invitations TO {grantee}"
        )
    )
    connection.execute(
        text(
            f"REVOKE INSERT, UPDATE, DELETE ON TABLE {namespace}.verified_identity_attributes FROM {grantee}"
        )
    )
    connection.execute(
        text(
            f"GRANT SELECT ON TABLE {namespace}.verified_identity_attributes TO {grantee}"
        )
    )
    connection.execute(
        text(f"REVOKE ALL ON TABLE {namespace}.external_identities FROM {grantee}")
    )
    connection.execute(
        text(f"GRANT SELECT ON TABLE {namespace}.external_identities TO {grantee}")
    )
