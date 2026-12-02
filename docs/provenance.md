# Template provenance

Imported on 2026-12-01 from the default branch (`main`) of
[the upstream Job Radar](https://github.com/om306316/AI-Job-Hunting)
at commit `63c9a00989aa9e1c971c20f70feafd63519f784a`.

The export contains the tracked product tree and test fixtures, not Git history,
operational databases, local configuration, access lists, notifications, or old
deployment evidence. The original operational README was not copied.

The opening action-button layout was subsequently adapted from upstream commit
`0efdba983e9cfe64a75756c27aa159fb652b28f4`: side-by-side official apply/removal
controls and four explicit tracking buttons, with compact responsive alignment.
This port retains the Data Engineer light/dark palette and existing tracking
handlers, owner permissions, filters and backend; upstream blue themes and
per-action colors were not imported. "Remove listing" is the same undoable
workspace-only dismissal previously labelled "Opening closed now".

| Historical documentation | What the pinned implementation actually does |
|---|---|
| Examples describe a 25-minute workflow timeout. | The job permits 180 minutes, with the refresh step capped at 170 minutes to leave time for persistence. Its bounded request settings are eight workers, a 15-second request timeout and an eight-page limit. Neither the timeout nor a past run guarantees completion or full coverage. |
| Email examples and past deliveries appear beside cloud setup. | GitHub Actions invokes `refresh-sync` (site only) and requires an unchanged second sync. Outlook is an optional local transport, not cloud email. |
| Historical roster and baseline counts refer to earlier expansions. | The pinned fixture names 249 requested employers and retains 75 earlier source entries. The catalog defines 265 source entries across 32 reader kinds, including generic discovery; configured does not mean completely monitored. |

During the initial import the workflow had no automatic trigger. The integrated
copy declares manual dispatch and two schedules (09:00 and 09:47 Asia/Kolkata),
but the job remains disabled by default. It checks the numeric target repository
and owner, `main`, explicit enablement, publication approval when public, and the
isolated Firebase/WIF pins. No existing Firebase project, accounts, workflow
receipt, or state snapshot was imported. First-scan membership is recorded in
this workspace's SQLite history, independently of any email delivery.

See the [administrator runbook](admin-runbook.md) and [cloud operations guide](operations.md)
before deployment. The live portals, deployed site, Google sign-in, and scheduled
workflow are not verified by local tests.
