# H2 identity and invitation security

Base: `e000d70`, branch `fix/product-hardening`, isolated `product-hardening`
checkout. Preserve H1 and recovered export commits. Stop before H3.

Policy: deep planning; dependency context; impact/security verification;
primary implementation and independent read-only security review.

Scope: identity onboarding/redemption, invitation RLS and narrowly scoped grants,
HTTP secret handling, minimal invitation UI wiring, forward migration and tests.
No existing records, application database, live inference, or UI redesign.

Confirmed defects: existing-account onboarding grants membership without consent;
pre-auth invitation redemption overwrites global credentials and leaves sessions
valid; admin-entered email is marked verified; invitation table lacks isolation.

User decision: require separately trusted email verification before new-account
activation. There is no email delivery/verification provider in this checkout.
Administrator-visible invitation tokens are not evidence of mailbox ownership.

Implementation plan:
1. Reproduce consent, credential overwrite, and secret-response defects.
2. Issue pending memberships and explicit activation/membership invitations.
   New accounts retain unverified email claims until trusted operator verification.
3. Serialize redemption with user-first locking; existing accounts authenticate
   as the invited user and never change credentials; activation installs only a
   first credential after verification and revokes preexisting sessions. Trusted
   verification rotates the administrator-visible secret; the replacement is
   written to an exclusive operator-selected file for out-of-band delivery.
4. Add forward-only-compatible nullable metadata, invitation RLS and column-level
   redemption grants. Preserve exact-token pre-auth access without tenant context.
5. Test expiration, replay, concurrent redemption, and cross-institution isolation
   against a disposable PostgreSQL instance, plus HTTP/privacy and unit checks.
6. Commit H2 separately and record limitations. Do not apply migration to existing DBs.

Verification limitations: this checkout has no trusted email-delivery provider.
The schema-owner CLI records an independently completed mailbox check and creates
an exclusive activation-secret file, but delivery and deletion of that file remain
operator responsibilities. No migration was applied to an existing database and
no live inference was run.
