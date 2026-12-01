# Data Engineer Job Radar: administrator runbook

Status: the separate Firebase project `data-engineer-job-radar` has been created
with billing disabled and no billing account. Its default native Firestore database
is in Mumbai (`asia-south1`, free tier, PITR disabled). The dedicated sync account
has only `roles/datastore.user`; the active WIF provider's exact claim condition
and mapping have been checked, with no user-managed service-account keys.
The verified resource identifiers are in [`infra/target.json`](../infra/target.json).
Google-only Auth and both new-project authorized domains are configured. The
approved co-owner membership was created privately and an idempotent repeat was
unchanged. Hosting and the committed Firestore rules are deployed at
https://data-engineer-job-radar.web.app/; anonymous protected reads are denied.
The first local baseline has synced 86 confirmed job records to Firestore and
passed the prepublication snapshot/artifact audit; the sanitized snapshot is
published to `tracker-state` at
`83c30fb6008b4f66cb96f9eb31d0f494f9efb50f`. The first hosted manual refresh
([run 46744691401](https://github.com/om306316/job-board-data-engineer/actions/runs/46744691401))
succeeded, including WIF authentication and state persistence; the latest
`tracker-state` commit is
`f4072928d6e0f7d5eb062fb6842c62374f337b42`. The workflow and refresh gate are
enabled. Actual owner sign-in and a natural scheduled refresh remain separate
acceptance checks. Every deployment
command in this runbook is for a human administrator. The setup helper does not
run `gcloud` or `firebase` or provision cloud resources, and
`python infra/data_radar_infra.py plan` only prints commands. The helper makes
two kinds of network call, and only these: `verify-workflow` reads the GitHub
repository API (and runs in the workflow), and the administrator-run
`owner-status` / `bootstrap-owner` call the Firestore REST API with the
administrator's own credentials, pinned to the approved project (they read
`privateConfig/owner`; only `bootstrap-owner --apply` writes, create-only, and it
is refused in CI; see section 6).

Target repository: `om306316/job-board-data-engineer` (repository ID
`1479396801`, owner ID `69048196`, default branch `main`, workflow
`.github/workflows/refresh.yml`). It is a new, isolated tracker: never reuse the
Firebase project, service accounts, pool, variables or state of any other
tracker.

## 1. Gates that keep the refresh off

All of these must pass; each is independent of the others.

| Layer | Mechanism | Fails closed when |
|---|---|---|
| 1. Kill switch | Repository variable `DATA_RADAR_REFRESH_ENABLED` must equal `true` (job `if`, evaluated without a runner, so a disabled job costs no minutes) | variable missing, `false`, or anything else |
| 2. Identity | Job `if` also requires `github.repository_id == '1479396801'`, `github.repository_owner_id == '69048196'`, `github.ref == 'refs/heads/main'` | a fork, rename-transfer lookalike, or non-default branch |
| 3. Pins | `verify-workflow` requires non-null Firebase pins in `infra/target.json` and requires `DATA_RADAR_FIREBASE_PROJECT`, `DATA_RADAR_WIF_PROVIDER`, `DATA_RADAR_SYNC_ACCOUNT` to equal the pinned values; it also calls `GET /repos/…` read-only and compares ID, owner ID, name, default branch and visibility | any pin is null, any variable differs, or the live repository does not match |
| 4. Publication | If the repository is **public**, `publication.public_state_approval` and `publication.audit_reference` must both be set in `infra/target.json` | public repository without recorded approval and audit |
| 5. Cloud trust | The Workload Identity provider only accepts this repository ID, owner ID, `main`, the exact workflow ref and `schedule`/`workflow_dispatch` events | anything else (Google rejects the token) |
| 6. State | `check-state-tree` allowlists `README.md`, `refresh-success.json`, `snapshot/manifest.json`, `snapshot/part-NNN.bin` only; restore refuses an empty or partial history unless a manual run sets `initialize_state=true` | stray files, missing snapshot |

Enablement order is deliberate: set `DATA_RADAR_REFRESH_ENABLED` **last**.

## 2. Decisions required before anything is created

1. **Account.** An owner-approved Google account that will own the new Firebase
   project. No account or project is guessed or assumed.
2. **Repository visibility.** The repository is currently public. Raw tracker
   state and logs are treated as **private**: employer-provided job text and
   error URLs can contain addresses or query parameters, so it cannot be
   certified public-safe. Choose one of:
   - make the repository private (an administrator GitHub setting; not done by
     this work), then record the decision; or
   - keep it public only after explicit approval **and** an audit of the
     repository, the `tracker-state` branch and workflow artifacts, recorded as
     `publication.public_state_approval` and `publication.audit_reference` in a
     reviewed commit. Approval given for any other repository does not apply.

   Decision recorded 2026-12-01: public, with approval and the prepublication
   audit in [publication-audit.md](publication-audit.md). The post-first-run
   review in section 10 is still required.
3. **Billing.** The project stays on the Spark plan. Do not enable billing,
   Blaze, paid Cloud Functions or Cloud Scheduler. Anything below that appears
   to need billing is a blocker to report, not a prompt to upgrade.

Use an isolated `CLOUDSDK_CONFIG` and an ADC file beneath that directory for setup.
Keep Firebase CLI configuration isolated with `XDG_CONFIG_HOME` too; do not reuse
another tracker's cached account. Set `GOOGLE_APPLICATION_CREDENTIALS` to that
isolated user ADC and `GOOGLE_CLOUD_QUOTA_PROJECT` to the new project when using
Firebase CLI with user ADC. The CLI needs the explicit quota header even when
`quota_project_id` is already set in ADC. This is not a billing-account attachment.

## 3. Create the isolated Spark project

1. In the Firebase console choose **Add project**, using a new project ID of your
   choosing. Do not enable Google Analytics.
2. Confirm the plan is Spark and billing is off:
   `gcloud billing projects describe PROJECT --format="value(billingEnabled)"`
   must print `False` (if the account lacks billing-read permission, confirm in
   the console under *Usage and billing*; do not attach a billing account).
3. Record the project ID and numeric project number. Choose a pool ID and a
   provider ID (lowercase letters, digits, hyphens; do not start with `gcp-`) and
   a sync service-account ID. Put them in `infra/target.json` through a reviewed
   commit. `python infra/data_radar_infra.py plan` then renders the exact
   commands for those values and refuses `demo-` project IDs.
4. Run the rendered commands in order. They enable only the APIs this design
   uses: Firestore, Firebase management, Hosting, Identity Toolkit (Auth),
   Firebase Rules, IAM, IAM Credentials, STS, Resource Manager and Service Usage.

### Default Firestore in India

`gcloud firestore databases create --database="(default)" --location=asia-south1`
(Mumbai). The location is permanent and cannot be changed later; `asia-south1` is
a supported Firestore location. Use the default database only (Spark includes
one). Verify with `gcloud firestore databases describe … --format="value(locationId,type)"`
→ `asia-south1 FIRESTORE_NATIVE`. Do not enable PITR, backups, clones or TTL:
they require billing.

### Google Authentication and authorized domains (console steps)

1. *Authentication → Get started → Sign-in method → Google → Enable*, with the
   project support email set to an owner-controlled mailbox. Enable **only**
   Google; leave Email/Password, anonymous and other providers off.
2. *Authentication → Settings → Authorized domains*: keep
   `PROJECT.web.app` and `PROJECT.firebaseapp.com` (the defaults) and add nothing
   else unless a custom domain is deliberately approved. Remove `localhost`
   after local testing.
3. Create a **Web app** (*Project settings → Your apps*) only to read its public
   configuration (`apiKey`, `authDomain`, `projectId`, `appId`).

The Firestore rules require a verified Google sign-in whose email appears in
`privateConfig/owner.emails` or `privateConfig/viewers.emails`; nothing else is
readable. Legacy single-owner `email` documents remain supported only when no
`emails` field exists. Both membership documents are unreadable from clients.

## 4. Sync service account and keyless Workload Identity Federation

The `plan` output creates:

- a dedicated service account with **only `roles/datastore.user`** on the
  project;
- a GitHub OIDC pool and provider (issuer
  `https://token.actions.githubusercontent.com`) whose attribute condition is

  ```
  assertion.repository_id == '1479396801' &&
  assertion.repository_owner_id == '69048196' &&
  assertion.ref == 'refs/heads/main' &&
  assertion.workflow_ref == 'om306316/job-board-data-engineer/.github/workflows/refresh.yml@refs/heads/main' &&
  assertion.event_name in ['schedule','workflow_dispatch']
  ```

  The attribute mapping reads only claims a normal job carries (`sub`,
  `repository_id`, `repository_owner_id`, `ref`, `workflow_ref`, `event_name`).
  `refresh.yml` is a normal job, not a reusable workflow, and GitHub documents
  `job_workflow_ref` only for jobs that use a reusable workflow, so the policy
  deliberately does not depend on it. `workflow_ref` is the ref path of the
  workflow file that is running. It pins the exact file on `main` only as
  strongly as write access to that file on `main` is controlled (branch
  protection / CODEOWNERS for `.github/workflows/`);

- one `roles/iam.workloadIdentityUser` binding on the service account for
  `principalSet://…/attribute.repository_id/1479396801` (numeric ID, so a
  deleted-and-recreated or renamed repository does not inherit trust).

No service-account key is ever created; the workflow uses
`google-github-actions/auth` with the provider and account variables only.

Check afterwards, and keep the output with the audit record:

```
gcloud iam workload-identity-pools providers describe PROVIDER --project PROJECT --location=global --workload-identity-pool=POOL --format="value(attributeCondition)"
gcloud projects get-iam-policy PROJECT --format=json     # sync account holds only roles/datastore.user
gcloud iam service-accounts keys list --iam-account SYNC_EMAIL   # must show no user-managed keys
```

**Residual risk (accepted, documented):** `roles/datastore.user` bypasses
Firestore security rules and IAM cannot restrict it per collection. Protection of
`privateConfig/*`, `applications/*`, `openingDismissals/*` and
`refreshRequests/*` therefore rests on code and tests: ordinary sync only
**reads** `privateConfig/owner` (and fails before any write if it is missing or
invalid) and never writes membership, applications or dismissals. Re-verify that
at every sync-code change.

### Possible platform blockers (check before relying on this design)

Provisioning confirmed the service APIs, service-account/WIF creation, Spark
Hosting, Google sign-in configuration and the free-tier default database.
The first workflow authentication still needs to confirm the actual OIDC exchange:

- the administrator needs permission to enable services, create service accounts
  and pools, and set the project IAM policy (typically project Owner);
- an organization policy could forbid external workload identity providers or
  service-account creation (a personal-account project normally has none);
- the new project has a free-tier default Firestore database and deployed
  Hosting without billing; real STS authentication must still be observed;
- the default Cloud Storage bucket needs billing and is not used here;
- the real token claim values and Google's evaluation of this provider are
  unobserved: `tests/test_infra.py` evaluates the rendered condition only against
  documented-claim fixtures, not against a real token or Google STS. If the
  first authentication fails because a claim differs, that is a safe failure,
  not a data risk; correct the condition from the observed claim and re-audit.

If any of these blocks the plan, stop and report; do not enable billing.

## 5. Site configuration and deployment

There is no `.firebaserc`: the explicit `--project` flag is the only target.
Never deploy while relying on a default or active project.

1. Create `site/public/config.json` (it is gitignored) with only the public Web
   app fields (`apiKey`, `authDomain`, `projectId`, `appId`; `messagingSenderId`
   and `measurementId` are tolerated). Check it:
   `python infra/data_radar_infra.py verify-site-config --file site/public/config.json`
   (rejects keys outside the public web-config set, credential-shaped values, a
   `projectId` that is not the pinned project and an unexpected `authDomain`).
2. `cd site`, `npm ci`, `npm run build`.
3. `python ../infra/data_radar_infra.py verify-bundle --dir dist` (re-checks the
   built `config.json` against the pin and rejects private keys, OAuth/GitHub
   tokens and service-account material anywhere in the built frontend).
4. `npx firebase deploy --project PROJECT --only firestore:rules,hosting`.
5. Open `https://PROJECT.web.app` and confirm sign-in is Google-only.

### Preventing cross-project writes

- `infra/target.json` is the single reviewed source of the project ID; the
  helper never accepts a project that differs from it.
- `bootstrap-owner` additionally needs `--confirm-project` equal to both
  `--project` and the pin, and refuses Application Default Credentials bound to
  another project, service-account credentials, and CI (`GITHUB_ACTIONS=true`).
- The workflow reads the project only from `DATA_RADAR_FIREBASE_PROJECT`, which
  `verify-workflow` compares to the pin before any credential is requested; the
  WIF provider is project-scoped and trusts only this repository.
- Deploy only with the explicit `--project`; confirm the project name shown in
  the Firebase CLI output before accepting.
- The old tracker's project ID appears nowhere in this repository.

## 6. Owner and viewer membership

`privateConfig/owner` is created **deliberately and only by an administrator**,
with an `emails` list of the explicitly approved workspace owners.
Ordinary refresh/sync never creates, changes or transfers it and never touches
`privateConfig/viewers`, applications, referrals, rejections or dismissals.
Each owner has equal application/referral, rejection, Undo, exact-ID dismissal,
search/filter and refresh controls on the same shared records. This is app access,
not Google Cloud IAM, GitHub access or permission to manage membership. The GitHub
refresh link still requires independent GitHub workflow authorization.

The client detects edit permission by reading the intentionally absent
`accessChecks/owner` document. Rules allow that probe only to verified owners;
it returns no membership data. Viewers remain read-only and cannot enroll anyone.

```
# interactive, human-run, with credentials for the pinned project
gcloud auth application-default login          # use the owner-approved account
python infra/data_radar_infra.py bootstrap-owner --project PROJECT --confirm-project PROJECT          # dry run
python infra/data_radar_infra.py bootstrap-owner --project PROJECT --confirm-project PROJECT --apply  # creates it
python infra/data_radar_infra.py owner-status --project PROJECT                                       # read-only check
```

- The comma-separated addresses come from an environment variable (default
  `DATA_RADAR_OWNER_EMAILS`, name selectable with `--email-env`; the former
  singular variable is accepted for compatibility) or a hidden prompt entered
  twice. They are never command-line arguments; output reports only account
  counts, never addresses. Do not write them to this repository, logs or bundles.
- The command is **create-only and idempotent**: re-running with the same
  membership, regardless of order, reports "unchanged"; any differing membership
  or malformed existing document exits with code 3 and writes nothing. Concurrent creation is handled
  with a "does not exist" precondition.
- Membership changes are intentionally **not** automated. If ever required, an
  administrator edits `privateConfig/owner` in the Firestore console, records the
  reason, and re-runs `owner-status`.
- Viewer membership is administrator-managed (`privateConfig/viewers` can only
  be written through the console or admin credentials; the rules and the sync
  never write it).
- The first sync fails before any write if owner membership is absent or invalid.
- Never seed a real address into any repository file, test fixture or workflow.

## 7. `tracker-state` branch and repository settings (administrator only)

Steps 1 and 2 were done at publication on 2026-12-01: `tracker-state` holds only
its README, and ruleset `tracker-state append-only` blocks deletion and
non-fast-forward updates with no bypass. Check with
`gh api repos/om306316/job-board-data-engineer/rules/branches/tracker-state`.

1. After approvals, create the durable history branch containing only a README:
   `git switch --orphan tracker-state`, add `README.md` (no state), commit, then
   `git push origin tracker-state`. The first workflow run needs a branch with
   history to fetch and refuses to guess.
2. Add a branch ruleset for `tracker-state` that blocks deletion and
   non-fast-forward updates (no force-push), keeping history append-only. The
   workflow also never force-pushes and never deletes records.
3. Set protections on `main` as you prefer; the workflow only needs read access
   to `main` and `contents: write` for `tracker-state` commits.
4. Merge/commit `infra/target.json` with the real pins on `main` (reviewed), then
   set variables:

   ```
   gh variable set DATA_RADAR_FIREBASE_PROJECT --repo om306316/job-board-data-engineer --body PROJECT
   gh variable set DATA_RADAR_WIF_PROVIDER      --repo om306316/job-board-data-engineer --body projects/NUMBER/locations/global/workloadIdentityPools/POOL/providers/PROVIDER
   gh variable set DATA_RADAR_SYNC_ACCOUNT      --repo om306316/job-board-data-engineer --body SA@PROJECT.iam.gserviceaccount.com
   ```

   No repository **secrets** are used.

## 8. Enabling, first run and disabling

Pre-enable checklist (all must be yes): owner approved; visibility decision made
and (if public) approval + audit recorded; project is Spark with billing off;
default Firestore is `asia-south1`; Google sign-in and authorized domains set;
rules and Hosting deployed with `--project`; WIF condition and IAM verified; owner
seeded and `owner-status` passes; `tracker-state` exists with its ruleset; pins
committed on `main`; the backend `refresh-sync`/`coverage-report` commands are
merged on `main`.

1. For a public deployment, collect the first site-only baseline **locally while
   the workflow is disabled**, using a new state directory and only the pinned
   project. Export with `job_tracker.cloud export --chunked`, generate the
   coverage report and run `publishable`. Audit the actual sanitized snapshot
   and artifact files against section 10, including a restore check. Only then
   append that snapshot to the existing protected `tracker-state` branch.
   Never upload an unreviewed first snapshot or artifact to a public repository.
2. Re-enable the workflow, which was also disabled on GitHub at publication:
   `gh workflow enable refresh.yml --repo om306316/job-board-data-engineer`.
   Set `DATA_RADAR_REFRESH_ENABLED=true` **last**. This permits the schedules
   (`30 3 * * *` and `17 4 * * *` UTC = 09:00 and 09:47 Asia/Kolkata), so do it
   when you are ready for them, and preferably outside 03:00–05:50 UTC.
3. Run **Actions → Refresh → Run workflow** with `initialize_state=false` to
   restore the audited baseline. Manual dispatch intentionally forces a refresh.
   The `initialize_state=true` path is only for an explicitly approved empty
   history in a private deployment; it cannot provide this public deployment's
   prepublication inspection. Later runs also leave the input false.
   Check the step summary and the `coverage-manual-…` artifact (sanitized
   `coverage.json`, `coverage.md`, `run-evidence.json`), then inspect Firestore
   usage and the `tracker-state` commit.
4. The first **scheduled** run is separate evidence (`coverage-scheduled-…`
   artifact, `scheduled_run_evidence: true`). Until it has occurred, scheduling
   is "configured but not yet observed".

Kill switch: delete or set `DATA_RADAR_REFRESH_ENABLED` to anything but `true`
(or `gh workflow disable refresh.yml`). To cut cloud trust, disable the WIF
provider or remove the `workloadIdentityUser` binding. A running collector is not
cancelled by the concurrency group (`cancel-in-progress: false`); wait for it or
cancel it deliberately.

## 9. Credentials and logs

- Frontend: only the public web-config fields; `verify-site-config` and
  `verify-bundle` block other keys and credential material. No service-account
  JSON or token ships in the bundle, and no address is seeded into the site.
- Workflow: no secrets, no long-lived keys, no mail transport; short-lived tokens
  from WIF only. `permissions` is `{}` at the workflow level and the job gets
  only `contents: write` and `id-token: write`.
- Logs: collector stderr and stdout pass through `scrub-stream` (addresses and
  URL query strings redacted). Failures print outcomes, not private text.
- Artifacts: only the sanitized `coverage-artifact/` directory is uploaded
  (14-day retention). The SQLite database, `needs-review.json`, pending digests
  and receipts are never uploaded.
- Public state: the receipt records only a run ID and timestamp. Notification
  receipts, email payloads, membership and addresses are never stored in
  `tracker-state` (this workflow has no mail transport at all).

## 10. Audit checklist before any publication

- [ ] `git ls-files` and history of the target repository contain no addresses,
      keys, tokens or the old tracker's identifiers.
- [ ] `tracker-state` contains only allowlisted files (`check-state-tree`).
- [ ] A restored snapshot has been reviewed for private candidate data; raw state
      is treated as private regardless.
- [ ] Artifacts from the first manual run contain only the sanitized files.
- [ ] Hosting bundle passes `verify-bundle`; rules deployed are the committed
      `site/firestore.rules`.
- [ ] IAM and WIF outputs match section 4.
- [ ] Approval and audit reference recorded in `infra/target.json` (public) or
      repository confirmed private.
