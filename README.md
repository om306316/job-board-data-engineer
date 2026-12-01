# Data Engineer Job Radar

An independent workspace for verified, full-time Data Engineering openings in India.
The tracker uses official employer inventories, durable SQLite state, a Firebase-backed
website, and optional local Outlook delivery. This repository does not contain a
resume, account membership, database, mail configuration or Firebase credentials.

See [template provenance](docs/provenance.md) for the exact upstream revision.
No live coverage, deployment, scheduled run or email delivery is implied by installing
the code. The refresh workflow starts disabled; never target another tracker.

## Local checks

Run `python -m unittest discover -s tests -q` from the repository root. The suite
uses synthetic records and temporary databases. From `site`, use `npm ci`,
`npm run build`, `npx playwright install chromium`, then `npm run test:emulators`
with Java 21+ available. The Auth and Firestore emulator fixtures use a demo project;
never supply production credentials or seed a real project with test membership.

Runtime state and configuration belong in the ignored `.tracker` directory.
The standalone cloud path is `python -m job_tracker refresh-sync`; it does not
load an email transport. The local Outlook commands require deliberate private
configuration and authorization. A tracking control never applies to a job.