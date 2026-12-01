# Data Engineer Job Radar: cloud refresh operations

Companion to [`admin-runbook.md`](admin-runbook.md). Production Hosting, rules,
Google-only Auth configuration and private co-owner membership are deployed.
Deployment is not proof of collection or scheduling: the
[publication record](publication-audit.md) distinguishes local baseline,
manual cloud and natural scheduled-run evidence.

## 1. What the workflow does

`.github/workflows/refresh.yml` is a GitHub Actions data-update job (not
scheduled agent work). Per run, in order:

1. Check out `main`; verify the pinned deployment target (fails closed).
2. Check out the approved public sanitized-history branch `tracker-state` and check its path
   allowlist.
3. Decide whether to do the expensive work from the durable same-day receipt.
4. Authenticate keylessly with Workload Identity Federation (only when work is
   needed).
5. Restore the checksummed chunked snapshot, refresh every employer source with
   bounded workers, and synchronize the Firestore site (no email, no mail
   transport).
6. Commit the success receipt only after the sync and its idempotency check.
7. Persist the new snapshot (and receipt) to `tracker-state` with a normal
   fast-forward push, even after a failed refresh, so partial history survives.
8. Build the per-employer coverage report, sanitize it, write the step summary
   and upload the sanitized artifact.

| Trigger | When | Behavior |
|---|---|---|
| Primary schedule | `30 3 * * *` UTC = 09:00 Asia/Kolkata | refreshes unless a post-09:00 IST success is already recorded for today |
| Recovery schedule | `17 4 * * *` UTC = 09:47 Asia/Kolkata | skips expensive work if today's post-09:00 IST receipt exists |
| `workflow_dispatch` | manual | forces a refresh; optional `initialize_state` only for the first run |

The site's **Retry workspace** button only reconnects the browser's Firestore
listeners. It does not collect jobs or launch a GitHub workflow. Until the first
tracker sync writes `trackerMeta/status.lastRefreshed`, the page correctly shows
the setup-pending message and no counts. The first local sync is complete; its
audited snapshot is published to `tracker-state` at
`83c30fb6008b4f66cb96f9eb31d0f494f9efb50f`. The first hosted manual refresh
succeeded in [run 46744691401](https://github.com/om306316/job-board-data-engineer/actions/runs/46744691401);
the workflow and gate are enabled. Its state commit is
`f4072928d6e0f7d5eb062fb6842c62374f337b42`. No natural scheduled run has yet
been observed.

Receipt rules (implemented in `job_tracker.cloud`): a success at or after 09:00
IST suppresses the backup; a pre-09:00 success does not; manual dispatch always
refreshes; an invalid or future receipt fails visibly instead of being
overwritten.

Settings preserved from the source workflow: one serialized run
(`concurrency: data-engineer-job-radar`, `cancel-in-progress: false`),
`--workers 8 --timeout 15 --max-pages 8`. The first full local collection took
about 90 minutes; 97 sources were complete, 146 incomplete and 22 failed. The
workflow timeout is 180 minutes to accommodate the observed duration and leave
time to persist state.

Deliberate deviation: the refresh step has its own 170-minute limit so that the
persist step still has about ten minutes of the 180-minute job. Without it, a slow
collector could consume the whole job and lose the state it had gathered. It is
unverified whether GitHub always runs `always()` steps after a job-level timeout;
the step-level limit avoids depending on that.

Concurrency note: GitHub keeps at most **one pending** run per concurrency group.
If several runs queue behind a long one, older pending runs are replaced. Because
the recovery run re-checks the receipt, a replaced pending run is recoverable;
a replaced pending manual dispatch must be re-triggered.

## 2. Exit codes and failure behavior

| `refresh-sync` result | Workflow outcome |
|---|---|
| `0` | success; receipt recorded; report built |
| `2` (partial/incomplete source outcomes) | warning, run continues to receipt and persist; coverage shows the unavailable sources |
| `1` (all sources failed or any other error) | job fails; no receipt; state is still persisted |
| owner document missing/invalid | fails **before any Firestore write** |

Truncated or malformed HTTP responses use the existing bounded transport retries;
exhaustion becomes an explicit `portal_unavailable` source outcome rather than
escaping the collection worker. This handling was added after the initial live
baseline encountered `http.client.IncompleteRead`. The interrupted attempt was
not published or represented as a successful collection.

`coverage-report` runs only after a successful refresh, so a failed run never
publishes a stale earlier run as if it were new. If the report step itself
fails, the job turns red even though the receipt and state are already persisted.
If the final push to `tracker-state` fails, no durable receipt exists and the
recovery run repeats the work.

## 3. Evidence: scheduled versus manual

Every run that reaches the sanitize step writes `run-evidence.json` and a step
summary table with `trigger_class` (`scheduled` or `manual`), the cron label
(primary/recovery), run ID/attempt, the schedule decision, and restore/refresh
outcomes. The artifact name is
`coverage-scheduled-<run_id>-<attempt>` or `coverage-manual-<run_id>-<attempt>`.

- Only an artifact with `scheduled_run_evidence: true` counts as an observed
  scheduled run.
- Manual dispatch runs never count toward "the schedule works".
- Until a scheduled artifact exists, report: **scheduling configured, not yet
  observed.**
- Skipped runs (receipt already present, or the job gate off) are recorded as
  such; a gate-off job has no runner and produces no artifact at all.

The artifact contains only sanitized files: `coverage.json`, `coverage.md`
(per-employer account of all 249 supplied names plus additional registry
employers, counts only, never job descriptions, matches, addresses or email
payloads), `latest-coverage.json`, `latest-profile.json` (per-company timing),
`cloud-result.json` (scrubbed) and `run-evidence.json`. Newly verified jobs,
retained older verified jobs, first discoveries and review candidates are
reported as separate counts; unavailable inventory is "Unavailable", never zero.
Never uploaded: the SQLite database, `needs-review.json`, pending digests,
receipts' private detail.

## 4. What to monitor

Thresholds are alert levels for operators, not measured values. Read actual
per-run sync counts, timings and state size separately from these planning figures.

| Resource | Where | Free-tier / planning figure (verify against current pricing pages) | Suggested alert |
|---|---|---|---|
| GitHub Actions minutes | Settings → Billing → Usage; run durations in the Actions tab | Standard hosted runners are free for public repositories; private repositories draw from included minutes (2,000 a month on the Free plan, Linux 1×). Provisional planning assumption: about 90 min per daily successful run ≈ 2,790 min/month, based on the first full local scan; worst case two 180-minute runs a day ≈ 11,160 min/month | any run above 120 min, or monthly use above 50% of included minutes |
| Firestore reads | Firebase console → Firestore → Usage; Cloud Monitoring `firestore.googleapis.com/document/read_count` | Spark default database: 50,000 reads/day (resets around midnight Pacific) | above 25,000/day |
| Firestore writes/deletes | same, `write_count`/`delete_count` | 20,000 writes and 20,000 deletes/day | above 10,000/day; any growth on an unchanged day (sync must be idempotent: a second sync after the first writes nothing) |
| Firestore stored data | Usage tab | 1 GiB | above 500 MiB |
| Firestore egress | Usage tab | 10 GiB/month | above 5 GiB |
| Hosting transfer | Hosting → Usage | about 360 MB/day (10 GB/month) data transfer on Spark; 10 GB stored (a non-Blaze project cannot deploy once over the storage cap, so delete old releases) | above 50%; any failed deploy |
| `tracker-state` growth | `git count-objects -vH` on a clone; branch size in the repository insights | the workflow splits the sanitized SQLite snapshot into checksummed 8 MiB parts with a 256 MiB cap (`MAX_STATE_SIZE`); the separate non-chunked export uses gzip | track bytes/commit; plan before total growth approaches repository size guidance |
| Run health | Actions tab; step summary | the 180-minute job limit | consecutive failures, or two consecutive runs without a `tracker-state` commit |

Why `tracker-state` growth matters: history is append-only (no force-push or
deletion of earlier discovery records), so storage only grows. If growth becomes
a problem, the safe response is a **reviewed** change that starts a successor
state branch from a verified snapshot and keeps the old branch; never rewrite or
delete the existing one.

GitHub disables scheduled workflows in public repositories after 60 days without
repository activity; whether the workflow's own `tracker-state` commits count as
activity is unverified. Monitor that the schedule keeps firing.

## 5. Access model and residual risk

- The workflow identity is keyless (WIF) and limited to the pinned repository ID,
  owner ID, `main`, this workflow file and the `schedule`/`workflow_dispatch`
  events. The dedicated sync account holds only `roles/datastore.user`.
- `roles/datastore.user` bypasses Firestore rules, and IAM cannot restrict it by
  collection. The guarantee that refresh never overwrites applications,
  referrals, rejections, dismissals, viewer membership or the owner comes from
  code and tests: ordinary sync only reads `privateConfig/owner` and writes
  tracker documents; owner bootstrap is a separate, administrator-only,
  create-only command. Re-audit the sync code after any change to it.
- No service-account keys, repository secrets or mail credentials exist.

## 6. Verified versus unverified

Verified locally (offline, deterministic):

- Workflow text contract: both crons, manual dispatch, concurrency, timeouts,
  gates, minimal permissions, SHA-pinned actions, no secrets/`--force`/mail
  variables/cache (`tests/test_workflow.py`).
- The workflow's real shell steps run under `bash` against a stub collector and a
  local bare repository: refresh exit codes and scrubbed logs, fast-forward-only
  persistence, receipt inclusion, unexpected files blocked, empty-history refusal
  (`tests/test_workflow.py`).
- Helper behavior: pin/identity checks, state allowlist, scrubbing, scheduled vs
  manual evidence, owner bootstrap dry-run/create-only/conflict/race handling
  against a local fake and a local HTTP stub, bundle/config checks, and the
  rendered WIF attribute condition/mapping against realistic normal-run claim
  fixtures (no `job_workflow_ref`) that accept only the intended schedule/manual
  run and reject other workflow/repository/owner/branch/event
  (`tests/test_infra.py`; a local evaluator, not Google's).
- The integrated `refresh-sync` creates no outbox, fails with exit 1 when all
  sources fail, runs sync twice and fails if the second writes anything.
  `coverage-report` writes `coverage.json` and `coverage.md` and fails when
  source outcomes are missing. Ordinary sync never writes the owner.
- The browser suite uses the real publisher and Auth/Firestore emulators on a
  demo project. A fresh site-only run marked its confirmed openings as the
  first scan without creating an email reservation. A second runner restored
  the checksummed snapshot, kept the original first-discovery and baseline
  fields, added one new job and left a direct/referral application unchanged.
  Repeating each sync caused zero writes. Structured locations, fit labels
  and display of the original required/preferred wording were checked in the UI;
  review candidates did not appear as confirmed openings.

Verified in the new production project:

- Spark/no-billing project, free-tier default Firestore in `asia-south1`,
  Google-only Auth configuration and exactly the two new-project Hosting domains.
- Both approved owners seeded with create-only administration; repeat bootstrap
  unchanged. No IAM or repository privilege grants accompany app ownership.
- Hosting serves the byte-identical tested bundle. Deployed Firestore rules match
  the committed rules; anonymous membership, capability and status reads are denied.
- Exact WIF condition/mapping, the repository-scoped impersonation binding,
  the sync account's sole `roles/datastore.user` project role, and no user keys.
- The hosted manual run completed in 60m43s. Pinned-target verification, actual
  Google WIF authentication, history restore, Firestore refresh, idempotency,
  state persistence, report sanitization and artifact upload all succeeded.
- The run recorded 73 complete, 158 incomplete and 34 failed employer outcomes;
  50 confirmed results and 14 review candidates. The site had 89 confirmed
  records after refresh, with 10 job-document writes plus metadata and zero
  writes on the repeat sync. Its `tracker-state` commit is recorded above.
- The actual snapshot and six uploaded artifacts passed the local privacy audit;
  the hosted run logs had no candidate/owner identity, credential or legacy-target
  matches. Snapshot SHA-256:
  `c1df68d37c089ff80a14c5c5df3576f5d3b29f253f8265ad11a2f34b069a16d7`.

Separate acceptance checks (record actual evidence, never infer from deployment):

- GitHub Actions evaluation of the workflow (`if` expressions, `vars`, OIDC
  claims, concurrency queueing, `always()` after a timeout). A static lint
  was done: `actionlint` 1.7.12 (downloaded temporarily, not committed) exited 0
  on `refresh.yml`; it does not evaluate hosted behavior. A successful manual run
  verifies its executed path, not rare queueing or timeout behavior.
- Each real owner's Google login and shared controls. Two-owner nonempty tracking
  and concurrency are emulator-verified; production membership alone is not a login.
- Quota use, `tracker-state` growth and the natural schedule. **A manual run
  never proves a scheduled run occurred.**
- Continued privacy review of public state/artifacts/logs after future changes.

## 7. Routine operations

- Daily: check the latest run summary and the `coverage-*` artifact; confirm the
  `tracker-state` commit and Firestore usage.
- Weekly: review failing/unavailable sources in `coverage.md`, quota headroom,
  `tracker-state` size and Actions minutes.
- Any change to `job_tracker/site_sync.py`, `site/firestore.rules` or
  `infra/target.json`: repeat the runbook audit checklist.
- To pause: unset `DATA_RADAR_REFRESH_ENABLED`; to resume, set it to `true` again
  (the next primary or recovery schedule, or a manual dispatch, then runs).
