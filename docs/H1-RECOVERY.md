# H1 recovery and assessment integrity

Recovered source: `C:/Users/ANVESH/Projects/VIORA-AI`, clean branch
`product/enrichment`, checkpoint `1da4b8898b3f4c2e924bd34c280fad88ad43f41c`.
Its parent `088d6ab` contains R5.11 exports; the WIP commit adds only a blank
line to `pdfExport.ts`. Both are preserved unchanged in this branch's ancestry.
The original workspace's `engineering-closure` checkout is older (`83871ed`).

H1 is isolated in `product-hardening` on `fix/product-hardening`, cloned locally
without hardlinks. The original checkout, ignored files, storage, and database
configuration are not copied or modified. No reset, migration, live inference,
or merge into main is authorized.

Planning policy: compact; dependency context; impact verification; implementation
by the primary agent, with a read-only reviewer requested by the code-review skill.
Scope: assessment repository, attempt persistence UI, focused regression tests,
and this recovery record. Existing authorization boundaries remain in place.

Plan:
1. Reproduce draft-dependent historical scores and result eligibility.
2. Use immutable result/assessment snapshots for denominators and deadlines.
3. Serialize autosaves, retain unsaved edits on failure/acknowledgement, and
   dispatch near-expiry changes before the server deadline without a grace period.
4. Run focused and affected checks, record limitations, commit H1 separately.

## Changes

- Subject/class rankings and absent-student trends use immutable result marks.
  Present students retain their own attempted version's denominator. For absence,
  which has no attempt version, use the largest maximum in the result snapshot,
  independently of the current draft and current roster. Empty result snapshots
  fail explicitly rather than substituting mutable draft marks.
- Evaluation dashboards and result publication use the published assessment
  deadline, matching student admission. Withdrawal and existing grading/active
  attempt gates remain intact.
- Save, read, and evaluation expiry agree on `now >= expires_at`. Remaining time
  rounds up so the final fractional second does not lock the editor prematurely.
- A revision-aware autosave queue serializes full-response writes, drains edits
  made during a save, and retains unsaved revisions on failure. Server
  acknowledgements no longer replace newer editor contents. The named 1,200 ms
  debounce is bypassed in the final 5,000 ms. These are client scheduling values,
  not a server grace period. Network failures remain visible; late requests are
  still rejected by the server.

Structural issue addressed: historical calculations depended on mutable draft
state. The existing large assessment repository remains otherwise unrefactored.
No schema, authorization, export, UI layout, or database record changes.

## Verification

- Initial backend regressions: eight failures reproduced the defects, including
  the real result-publication entry point. Additional final-second rounding and
  clean-autosave races were also observed failing before their fixes.
- Focused backend suite: 15 passed, using repository policies with mocked
  persistence/institution boundaries and a fixed clock for near-expiry saving.
- Full backend suite: 174 passed, 90 skipped. `VIORA_TEST_DATABASE_URL`,
  `DATABASE_URL`, and `MIGRATION_DATABASE_URL` were disabled for the test process.
  PostgreSQL integration/RLS execution is therefore not claimed.
- Web suite: 31 passed, including five autosave regressions. `npm run build`
  passed TypeScript and Vite; existing bundle-size warning remains.
- `ruff check .` and `git diff --check` passed.
- Independent review found the fractional-second lockout; fixed and verified.
  Follow-up review reported no remaining blockers.

The first sandboxed full backend run had seven Windows hard-link permission
failures. The same suite passed outside that restriction without storage changes:

- `test_personal_learning_private_attachments_upload_ocr_grounding_and_isolation`
- `test_evidence_consistency_determinism_resource_limits_and_derived_contract`
- `test_local_artifact_store_uncommitted_cleanup`
- `test_storage_immutable_roundtrip_and_ports_compatibility`
- `test_storage_streaming_oversize_and_incomplete_write_cleanup`
- `test_storage_concurrent_immutable_writes`
- `test_storage_integrity_tamper_and_missing_errors`

No live inference or database reset was run. Original `product/enrichment`
remained clean at `1da4b88` after verification. The recovered WIP/export changes
did not prevent the build, so no development had to be removed or reverted.
