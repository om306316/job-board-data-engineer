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

## First-data publication gate

This audit covers the code that produces public state, not any real snapshot.
The actual first sanitized snapshot and artifacts must be inspected locally
**before** their initial public publication. After the subsequent manual cloud
run, also review its `tracker-state` commit and uploaded coverage artifact against
the runbook's audit checklist (section 10). Record each result separately here.
Membership is never part of public state.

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

The co-owner implementation and resource pins were published at
`d7eb9ee5cdb337a1ba452d7a25a5de46fb994bd3` after checking tracked files, the
production bundle and all 173 historical blobs against the private candidate and
owner identifiers and credential patterns: no findings. Production bootstrap
created the approved membership; a repeat reported unchanged. The deployed rules
match that revision, and anonymous reads of owner/viewer membership, the owner
capability probe and tracker status all returned HTTP 403. The deployed public
configuration contains only the four Firebase web-app fields.

The bounded HTTP transport recovery was published at
`14a3e2c55ac24b8d38d16b8923055ff09febc620` after the live first scan reproduced
a truncated-response exception. Focused transport tests and the full Python
suite pass; tracked files, bundle and 176 historical blobs again produced zero
private identity or credential findings.

Production Hosting serves the tested bundle at
https://data-engineer-job-radar.web.app/. The live default Firestore is free-tier
in `asia-south1`; Google is the only enabled provider and only the two project
Hosting domains are authorized. Deployed rules match the published rules, and
unauthenticated reads of membership, capability and tracker status are denied.
The project has no billing account.

## First local baseline audit (2026-12-02)

The private, site-only first scan recorded explicit outcomes for all 265
configured sources: 97 complete, 146 incomplete and 22 failed. It identified 86
confirmed jobs and 39 review candidates; only the 86 confirmed jobs were synced
to `trackerJobs`. The first sync wrote 86 job documents plus tracker metadata
(87 writes total); an identical second sync wrote zero. No digest or notification
records were created.

Before any state publication, the chunked sanitized snapshot was restored and
audited against the private baseline. The restored snapshot emitted the same 86
Firestore documents and metadata. The audit found the expected tables only
(265 coverage rows, 15,780 job/URL rows, one run, zero outbox/outbox-job rows),
checked 31,834 database/text values and all six proposed artifacts, and found
zero private identity or credential matches. Snapshot SHA-256:
`bc5572f7ddb33eee20edba6adce2ac394a87aa44813768e56680eb46a73bd792`.
The observed first collection took about 90 minutes.

This local audit authorized publication of this exact sanitized snapshot. It
was published by fast-forward-only commit
`83c30fb6008b4f66cb96f9eb31d0f494f9efb50f` on `tracker-state`, after the branch
allowlist check.

## First hosted manual refresh (2026-12-01 UTC)

[GitHub Actions run 46744691401](https://github.com/om306316/job-board-data-engineer/actions/runs/46744691401)
completed successfully in 60m43s on `main` commit
`8e30d6c9e51d40322a9c20a466a9adc03c235a52`. Target verification, real WIF
authentication, durable-history restore, Firestore sync, receipt creation,
state persistence, coverage generation, sanitization and upload all succeeded.
The run was **manual** (`workflow_dispatch`), not scheduled.

The run recorded 73 complete, 158 incomplete and 34 failed outcomes from all
265 sources; 50 confirmed results and 14 review candidates. Firestore retained
the baseline and now has 89 confirmed job records. The refresh wrote 10 job
documents plus tracker metadata; the second sync wrote zero. The workflow's
fast-forward-only state commit is
`f4072928d6e0f7d5eb062fb6842c62374f337b42`; its snapshot SHA-256 is
`c1df68d37c089ff80a14c5c5df3576f5d3b29f253f8265ad11a2f34b069a16d7`.

The restored state and all six actual uploaded artifacts were audited: 530
coverage rows, 16,078 job rows, 16,079 URL rows, two runs and zero outbox rows;
32,697 database/text values checked with zero private identity or credential
findings. The 316,754-character public workflow log was also checked for
candidate/owner identifiers, secrets and old-target references, with no findings.

The refresh workflow and gate are now enabled. Both owners' actual Google
sign-ins are still unverified, and no natural scheduled run has yet been
observed; the manual run does not count as schedule evidence.
