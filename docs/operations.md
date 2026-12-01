# Data Engineer Job Radar: cloud refresh operations

Companion to [`admin-runbook.md`](admin-runbook.md). Status of everything below:
**configured locally, not enabled, not observed.** No live collection, cloud call,
GitHub Actions evaluation or scheduled run has taken place for this repository.

## 1. What the workflow does

`.github/workflows/refresh.yml` is a GitHub Actions data-update job (not
scheduled agent work). Per run, in order:

1. Check out `main`; verify the pinned deployment target (fails closed).
2. Check out the private-history branch `tracker-state` and check its path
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

Receipt rules (implemented in `job_tracker.cloud`): a success at or after 09:00
IST suppresses the backup; a pre-09:00 success does not; manual dispatch always
refreshes; an invalid or future receipt fails visibly instead of being
overwritten.

Settings preserved from the source workflow: one serialized run
(`concurrency: data-engineer-job-radar`, `cancel-in-progress: false`), job
timeout 90 minutes, `--workers 8 --timeout 15 --max-pages 8`. Do not assume the
new workload always finishes inside 90 minutes.

Deliberate deviation: the refresh step has its own 80-minute limit so that the
persist step still has about ten minutes of the 90-minute job. Without it, a slow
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

Thresholds are alert levels for operators, not measured values. Nothing has been
measured yet.

| Resource | Where | Free-tier / planning figure (verify against current pricing pages) | Suggested alert |
|---|---|---|---|
| GitHub Actions minutes | Settings → Billing → Usage; run durations in the Actions tab | Standard hosted runners are free for public repositories; private repositories draw from included minutes (2,000 a month on the Free plan, Linux 1×). Planning assumption: about 15 min a run ≈ 465 min/month; worst case two 90-minute runs a day ≈ 5,580 min/month | any run above 60 min, or monthly use above 50% of included minutes |
| Firestore reads | Firebase console → Firestore → Usage; Cloud Monitoring `firestore.googleapis.com/document/read_count` | Spark default database: 50,000 reads/day (resets around midnight Pacific) | above 25,000/day |
| Firestore writes/deletes | same, `write_count`/`delete_count` | 20,000 writes and 20,000 deletes/day | above 10,000/day; any growth on an unchanged day (sync must be idempotent: a second sync after the first writes nothing) |
| Firestore stored data | Usage tab | 1 GiB | above 500 MiB |
| Firestore egress | Usage tab | 10 GiB/month | above 5 GiB |
| Hosting transfer | Hosting → Usage | about 360 MB/day (10 GB/month) data transfer on Spark; 10 GB stored (a non-Blaze project cannot deploy once over the storage cap, so delete old releases) | above 50%; any failed deploy |
| `tracker-state` growth | `git count-objects -vH` on a clone; branch size in the repository insights | the workflow splits the sanitized SQLite snapshot into checksummed 8 MiB parts with a 256 MiB cap (`MAX_STATE_SIZE`); the separate non-chunked export uses gzip | track bytes/commit; plan before total growth approaches repository size guidance |
| Run health | Actions tab; step summary | the 90-minute job limit | consecutive failures, or two consecutive runs without a `tracker-state` commit |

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

Not verified (needs the real environment):

- GitHub Actions evaluation of the workflow (`if` expressions, `vars`, OIDC
  claims, concurrency queueing, `always()` after a timeout). Only a static lint
  was done: `actionlint` 1.7.12 (downloaded temporarily, not committed) exited 0
  on `refresh.yml`; it does not evaluate hosted behavior, and no hosted run was
  performed.
- Any Google/Firebase behavior: project creation on Spark, the Firestore location
  creation, Google sign-in, authorized domains, WIF trust (the rendered
  `workflow_ref` condition is only checked locally against claim fixtures in
  `tests/test_infra.py`, not by Google STS, and real token claims are
  unobserved), IAM propagation, rules deploy, Hosting deploy, real
  Firestore read/write counts.
- A real run duration, real quota use, `tracker-state` growth, and any scheduled
  run. **Scheduling is configured but not yet observed.**
- Organization-policy or permission blockers for WIF/service accounts on the
  intended account.
- That no private data remains in raw state/logs (it is treated as private; only
  sanitized artifacts are intended to be shared).

## 7. Routine operations

- Daily: check the latest run summary and the `coverage-*` artifact; confirm the
  `tracker-state` commit and Firestore usage.
- Weekly: review failing/unavailable sources in `coverage.md`, quota headroom,
  `tracker-state` size and Actions minutes.
- Any change to `job_tracker/site_sync.py`, `site/firestore.rules` or
  `infra/target.json`: repeat the runbook audit checklist.
- To pause: unset `DATA_RADAR_REFRESH_ENABLED`; to resume, set it to `true` again
  (the next primary or recovery schedule, or a manual dispatch, then runs).
