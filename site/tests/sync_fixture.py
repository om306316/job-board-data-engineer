"""Publish synthetic collector records through the real sync path to the UI test emulator."""
import json
import os
import sys
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

from job_tracker.cloud import export_state, restore_state
from job_tracker.eligibility import evaluate
from job_tracker.models import Company, Coverage
from job_tracker.site_sync import Firestore, sync
from job_tracker.sources import structured_job
from job_tracker.store import Store


def posting(identifier, requirement, title="Data Engineer II"):
    company = Company("Contract fixture", "https://example.com/careers")
    url = f"https://example.com/jobs/{identifier}"
    job = structured_job(company, {
        "identifier": identifier, "title": title, "url": url, "employmentType": "Full-time",
        "description": "Build production ETL pipelines in Azure Data Factory using SQL and Databricks.",
        "jobLocation": [{"address": {"addressLocality": city, "addressCountry": "India"}}
                        for city in ("Bengaluru", "Pune")],
    }, url)
    job.required_qualifications, job.verified = requirement, True
    evaluate(job)
    return job


def run(phase, root):
    if phase not in ("first", "second"):
        raise ValueError("Expected first or second fixture run")
    state, chunks = root / phase, root / "chunks"
    if phase == "second":
        restore_state(chunks, state)
    jobs = [
        posting("three", "Minimum 3 years of data engineering experience required, with 5 years of Databricks preferred."),
        posting("four", "Minimum 4 years of data engineering experience required, with 2 years of Databricks preferred."),
        posting("review", "Experience unavailable.", "Data Engineer"),
    ]
    if phase == "second":
        jobs.append(posting("new", "2 years of data engineering experience."))
    instant = "2026-12-01T04:00:00+00:00" if phase == "first" else "2026-12-02T04:00:00+00:00"
    # Fixed loopback endpoint and demo project: no credential lookup or real Firestore writes.
    with patch.dict(os.environ, FIRESTORE_EMULATOR_HOST="127.0.0.1:8080", JOB_TRACKER_REFRESH_MODE="cloud"), \
            patch("job_tracker.store.now", return_value=instant), closing(Store(state)) as store:
        remote = Firestore({"project_id": "demo-data-engineer-job-radar"})
        store.save_run(store.start_run(), [Coverage(
            "Contract fixture", "complete", "https://example.com/careers", len(jobs),
            len(jobs) - 1, [], jobs, needs_review=1)], prepare_digest=False)
        first = sync(store, remote)
        repeat = sync(store, remote)
        outbox = store.db.execute("SELECT COUNT(*) FROM outbox").fetchone()[0]
    if phase == "first":
        export_state(state, chunks, chunked=True)
    return {"jobWrites": first["job_writes"], "repeatWrites": repeat["writes"], "outbox": outbox}


if __name__ == "__main__":
    print(json.dumps(run(sys.argv[1], Path(sys.argv[2]))))
