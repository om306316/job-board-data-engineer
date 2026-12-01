# Publication approval and audit

This record backs `publication.public_state_approval` and
`publication.audit_reference` in `infra/target.json`.

## Decision

On 2026-12-01 the repository owner approved keeping
`om306316/job-board-data-engineer` **public**, including the tracker data and the
`tracker-state` history, as was done for the previous site. Approval for any other
repository, project or tracker does not apply here.

The approval does not extend to private data. These must never be published:
the resume; the candidate's name, contact details or employment history; owner or
viewer addresses; credentials or tokens; mail payloads or receipts; and
user-owned application, referral, rejection or dismissal records.

## Prepublication audit (2026-12-01)

Scope: every blob and commit message added to `main` after the README-only
commit `0f410091602204fde7380d68e0ddc5495430d3c0`, up to the commit that adds this
record, including historical versions of every tracked path. No binary blobs.

| Check | Result |
|---|---|
| Resume address, phone, profile URL and full name, compared against the private source without printing them | none in any blob or commit message |
| Resume prose (all seven-word word sequences) | none reproduced |
| Employer names next to the resume's employment dates | none; Tech Mahindra appears only as a requested target employer |
| Candidate profile | non-identifying skill terms and an experience window only (`job_tracker/profile.py`) |
| Addresses | synthetic `example.com`/`example.test` fixtures, GitHub noreply trailers and npm package metadata only |
| Credential patterns (Google API keys, private keys, service-account JSON, GitHub/Slack/AWS tokens, OAuth tokens, refresh-token values, client secrets, passwords) | only deliberate detector fixtures in `tests/test_infra.py` |
| Risky files (`.tracker`, databases, PDFs, `config.json`, `.firebaserc`, `.env`, keys) | none tracked |
| Previous tracker identifiers (Firebase project, Hosting domain, workload identity, owner) | none; `docs/provenance.md` cites only the public upstream repository |
| Commit identity | unpublished commits were re-attributed to the account's GitHub noreply address before publishing; no personal or corporate address is in published commit metadata |
| Emulator sign-in placeholder in `site/src/main.tsx` | reachable only in a Vite development build with `emulator: true` |

### Public tracker-state contents

The workflow's `check-state-tree` allowlists only `README.md`,
`refresh-success.json`, `snapshot/manifest.json` and `snapshot/part-NNN.bin`.
The snapshot is the sanitized SQLite export from `job_tracker/cloud.py`
(`sanitize_export`): its tables are `runs`, `coverage`, `jobs`, `urls`, `outbox`
and `outbox_jobs`. Outbox payloads, receipts and errors are blanked; job and
coverage URLs and errors are scrubbed, or the export is refused. Membership,
applications, referrals, rejections and dismissals live only in Firestore and are
not in the snapshot. `refresh-success.json` holds only a run ID and timestamp.
`tests/test_cloud.py` checks that synthetic recipient addresses and payloads do not
survive export.

## Initial tracker-state (2026-12-01)

`tracker-state` was created as a parentless commit containing only `README.md`
(no snapshot or receipt), attributed to the GitHub noreply address, and passed
`check-state-tree` before it was pushed. Ruleset `tracker-state append-only` blocks
deletion and non-fast-forward updates. The refresh workflow was also disabled on
GitHub at publication; the repository-variable kill switch remains unset.

## Still required after the first manual run

This audit covers the code that produces public state, not any real snapshot.
After the first manual run, review the `tracker-state` commit and the uploaded
coverage artifact against the runbook's audit checklist (section 10) and record the
result here. Membership is never part of public state.

## Co-owner setup audit (2026-12-01)

The new project and verified resource pins are now recorded in `infra/target.json`.
Billing is disabled, Firestore is the free-tier default database in Mumbai, and
the dedicated sync identity has only `roles/datastore.user` with keyless WIF.
No previous project or account membership was reused.

Workspace ownership now supports multiple explicitly approved Google accounts.
Their addresses are supplied privately to an administrator-only, create-only
bootstrap; neither the repository nor the bundle contains them. Both membership
documents are denied to browser clients. An empty rules-authorized capability
probe provides edit permission without returning an owner address or list.
Ordinary sync validates membership but cannot create or modify it.

Emulator rules and two separate browser contexts verify equal owner controls,
shared tracking, read-only viewers, denied outsiders and tracking preservation
through restored backend refresh. These are emulator observations, not proof of
either real Google account signing in to the deployed site.
