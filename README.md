# tracker-state

Append-only refresh history for Data Engineer Job Radar. Only
`.github/workflows/refresh.yml` on `main` writes here, with normal fast-forward
commits. Do not force-push, rewrite or delete this branch.

Allowed files: `README.md`, `refresh-success.json`, `snapshot/manifest.json` and
`snapshot/part-NNN.bin`. The snapshot is the sanitized tracker export: employer job
listings, coverage and run metadata. It holds no resume, membership, addresses,
applications, referrals, dismissals, mail payloads or credentials.

This branch is public by owner decision; see `docs/publication-audit.md` on `main`.
