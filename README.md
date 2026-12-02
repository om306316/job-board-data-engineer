# Data Engineer Job Radar

An independent workspace for verified, full-time Data Engineering openings in India.
The tracker uses official employer inventories, durable SQLite state, a Firebase-backed
website, and optional local Outlook delivery. This repository does not contain a
resume, account membership, database, mail configuration or Firebase credentials.

See [template provenance](docs/provenance.md) for the exact upstream revision.
Installing the code alone performs no live collection or email delivery. The
deployed workspace, audited baseline and first hosted refresh are recorded below.
The refresh workflow is enabled; its first manual cloud run succeeded. The first
natural scheduled run has not yet been observed.

[Open the deployed tracker](https://data-engineer-job-radar.web.app/) and continue
with an approved Google account. Production Hosting, Google-only Auth configuration,
Firestore rules and private co-owner membership were deployed on 2026-12-01.
Actual owner sign-in and the first natural scheduled refresh are separate acceptance
checks; see the operations record for current evidence.

[Administrator setup and deployment](docs/admin-runbook.md) covers the new Spark
project, verified Google owners, optional read-only viewers, Firestore, Hosting, keyless
workflow identity and a new `tracker-state` branch. The repository and its
`tracker-state` history are public by owner decision, recorded with its audit in
[publication audit](docs/publication-audit.md). Approve account roles before seeding
membership. The production resource pins are public; owner/viewer addresses remain
private in Firestore and never ship in this repository or frontend bundle.

[Refresh operations](docs/operations.md) covers manual dispatch, the 09:00 IST
primary and 09:47 IST recovery schedules, quota monitoring, failure recovery
and reading the separate manual/scheduled evidence. The production pins and
refresh gate are configured. An emulator or manual run is not evidence that
the schedule fired.

[Matching and ranking](docs/matching.md) explains confirmed versus review-only
openings, four-year stretches, stack gaps and the strong-fit gates.

## Employer coverage

The catalog also includes phData, Capco, MiQ Digital, Tide, Zeta, Nium, Brillio
and Blend360 through the existing Greenhouse, Lever and SmartRecruiters readers.
Their public inventories were checked independently on 2026-12-02; they extend,
rather than replace, the original roster. An accessible feed does not guarantee
a suitable opening: India location, full-time employment, experience, role duties,
skill-gap scoring and live application checks still apply. New sources enter the
deployed workspace only after the updated collector runs successfully.

Run `python -m job_tracker coverage-report --state-dir .tracker --output-dir .tracker/reports`
after a collection. It reads the latest completed observation without contacting any portal,
Firebase or email provider. An interrupted or missing latest run is an error, not a successful
zero-results report. `coverage.json` contains count-only company/board outcomes and full
diagnostic blockers; `coverage.md` summarizes employers and sources separately. Missing
outcomes fail the report command after writing the gaps. A failed/incomplete employer does
not prove historical openings closed. First discoveries are a subset of current verified
matches; older retained matches are not fresh confirmations. Unknown inventory totals are
unavailable, not zero. Some requested names share a board and others require multiple boards;
use unique sources for totals.

For an explicitly **unobserved** registry reconciliation, use `coverage-report --catalog-only
--output-dir .tracker/roster`. This does not read or create a database and must not be used
as evidence that collectors worked.

## Local checks

Run `python -m unittest discover -s tests -q` from the repository root. The suite
uses synthetic records and temporary databases. From `site`, use `npm ci`,
`npm run build`, `npx playwright install chromium`, then `npm run test:emulators`
with Java 21+ and Python on `PATH` (`PYTHON` can point to its executable).
The browser suite uses the actual backend to sync synthetic jobs to the emulator,
restore a second runner's state, and check first-scan membership, application history
and zero writes on an unchanged sync. The Auth and Firestore fixtures use a demo project;
never supply production credentials or seed a real project with test membership.

Runtime state and configuration belong in the ignored `.tracker` directory.
The standalone cloud path is `python -m job_tracker refresh-sync`; it does not
load an email transport. The local Outlook commands require deliberate private
configuration and authorization. A tracking control never applies to a job.