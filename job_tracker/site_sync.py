"""Idempotent tracker-owned Firestore documents; never writes applications."""
import hashlib
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen

from .digest import description
from .eligibility import confirmed
from .models import Job
from .store import StateError


def document_id(company, job_id):
    return hashlib.sha256((company + "\0" + job_id).encode()).hexdigest()


def encode(value):
    if value is None:
        return {"nullValue": None}
    if isinstance(value, bool):
        return {"booleanValue": value}
    if isinstance(value, int):
        return {"integerValue": str(value)}
    if isinstance(value, list):
        return {"arrayValue": {"values": [encode(v) for v in value]}}
    if isinstance(value, dict):
        return {"mapValue": {"fields": {k: encode(v) for k, v in value.items()}}}
    return {"stringValue": str(value)}


def decode(value):
    if "arrayValue" in value:
        return [decode(v) for v in value["arrayValue"].get("values", [])]
    if "mapValue" in value:
        return {k: decode(v) for k, v in value["mapValue"].get("fields", {}).items()}
    if "integerValue" in value:
        return int(value["integerValue"])
    return next(iter(value.values()))


def config(directory):
    path = Path(directory) / "site-config.json"
    data = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    if not isinstance(data, dict):
        raise StateError("site-config.json must be an object")
    data["project_id"] = os.getenv("JOB_TRACKER_FIREBASE_PROJECT") or data.get("project_id")
    if not isinstance(data["project_id"], str) or not re.fullmatch(r"[a-z][a-z0-9-]{4,28}[a-z0-9]", data["project_id"]):
        raise StateError("Site not configured: set JOB_TRACKER_FIREBASE_PROJECT or private project_id")
    return {"project_id": data["project_id"]}


class Firestore:
    def __init__(self, settings):
        project = settings["project_id"]
        host = os.getenv("FIRESTORE_EMULATOR_HOST")
        self.credentials = None
        self.read_count = 0
        if host:
            if not project.startswith("demo-") or host not in ("127.0.0.1:8080", "localhost:8080"):
                raise StateError("Emulator sync requires a demo- project on localhost:8080")
            origin = "http://" + host
        else:
            origin = "https://firestore.googleapis.com"
            try:
                import google.auth
                self.credentials, credential_project = google.auth.default(
                    scopes=["https://www.googleapis.com/auth/datastore"])
                if credential_project and credential_project != project:
                    raise StateError("Credential project does not match configured tracker project")
                self._refresh_credentials()
            except ImportError as exc:
                raise StateError("Install requirements-site.txt for authenticated site sync") from exc
            except google.auth.exceptions.GoogleAuthError as exc:
                raise StateError("Firebase admin authentication failed: " + str(exc)) from exc
        self.base = origin + "/v1/projects/{}/databases/(default)/documents".format(quote(project, safe=""))

    def _refresh_credentials(self):
        from google.auth.transport.requests import Request as AuthRequest
        from google.auth.exceptions import GoogleAuthError
        from requests import Session
        from requests.adapters import HTTPAdapter
        from urllib3.util.retry import Retry
        try:
            with Session() as session:
                # GitHub's identity-token endpoint can transiently return 5xx after a long scrape.
                adapter = HTTPAdapter(max_retries=Retry(
                    total=2, backoff_factor=1, allowed_methods=frozenset(["GET"]),
                    status_forcelist=(500, 502, 503, 504)))
                session.mount("https://", adapter)
                session.mount("http://", adapter)
                self.credentials.refresh(AuthRequest(session=session))
        except GoogleAuthError as exc:
            raise StateError("Firebase authentication refresh failed: " + str(exc)) from exc

    def request(self, method, suffix, body=None):
        headers = {"Content-Type": "application/json"}
        if self.credentials:
            if not self.credentials.valid:
                self._refresh_credentials()
            headers["Authorization"] = "Bearer " + self.credentials.token
        elif os.getenv("FIRESTORE_EMULATOR_HOST"):
            headers["Authorization"] = "Bearer owner"
        request = Request(self.base + suffix, data=json.dumps(body).encode() if body is not None else None,
                          method=method, headers=headers)
        try:
            with urlopen(request, timeout=30) as response:
                return json.load(response)
        except HTTPError as exc:
            if method == "GET" and exc.code == 404:
                return None
            raise StateError("Firestore {} failed with HTTP {}".format(method, exc.code)) from exc
        except URLError as exc:
            raise StateError("Firestore transport failed: " + str(exc.reason)) from exc

    def get(self, collection, identifier):
        result = self.request("GET", "/" + collection + "/" + identifier)
        self.read_count += 1
        return {k: decode(v) for k, v in result.get("fields", {}).items()} if result else None

    def all(self, collection):
        records, token = {}, None
        while True:
            params = {"pageSize": 1000}
            if token:
                params["pageToken"] = token
            result = self.request("GET", "/" + collection + "?" + urlencode(params)) or {}
            self.read_count += max(1, len(result.get("documents", [])))
            for doc in result.get("documents", []):
                records[doc["name"].rsplit("/", 1)[1]] = {
                    k: decode(v) for k, v in doc.get("fields", {}).items()}
            token = result.get("nextPageToken")
            if not token:
                return records

    def open_jobs(self):
        rows = self.request("POST", ":runQuery", {"structuredQuery": {
            "from": [{"collectionId": "trackerJobs"}],
            "where": {"fieldFilter": {"field": {"fieldPath": "closed"},
                                     "op": "EQUAL", "value": {"booleanValue": False}}}}})
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise StateError("Invalid Firestore open-job query response")
        records = {}
        for row in rows:
            if "document" not in row:
                if "readTime" not in row:
                    raise StateError("Incomplete Firestore open-job query response")
                continue
            doc = row["document"]
            identifier = doc["name"].rsplit("/", 1)[1]
            record = {k: decode(v) for k, v in doc.get("fields", {}).items()}
            if identifier in records or record.get("closed") is not False:
                raise StateError("Firestore open-job query returned invalid records")
            records[identifier] = record
        self.read_count += max(1, len(records))
        return records

    def put(self, collection, identifier, data):
        if collection != "trackerJobs" and (collection, identifier) != ("trackerMeta", "status"):
            raise StateError("Sync may write only tracker-owned job and status documents")
        self.request("PATCH", "/" + collection + "/" + identifier,
                     {"fields": {k: encode(v) for k, v in data.items()}})


def snapshot(store):
    baseline = store.db.execute(
        "SELECT id FROM outbox WHERE status='accepted' ORDER BY created LIMIT 1").fetchone()
    baseline_ids = set()
    if baseline:
        baseline_ids = {(r["company"], r["job_id"]) for r in store.db.execute(
            "SELECT company,job_id FROM outbox_jobs WHERE digest_id=?", (baseline["id"],))}
    latest = store.status()
    documents, closed_ids = {}, {}
    for row in store.db.execute("SELECT * FROM jobs"):
        identifier = document_id(row["company"], row["job_id"])
        if not row["active"]:
            closed_ids[identifier] = "absent_from_complete_inventory"
            continue
        if not row["eligible"]:
            closed_ids[identifier] = "no_longer_confirmed"
            continue
        job = Job(**json.loads(row["data"]))
        if not confirmed(job):
            closed_ids[identifier] = "no_longer_confirmed"
            continue
        found = datetime.fromisoformat(row["first_discovered"]).astimezone(
            timezone(timedelta(hours=5, minutes=30))).date().isoformat()
        documents[identifier] = {
            "company": job.company, "jobId": job.job_id, "title": job.title,
            "applyUrl": job.url, "location": job.location,
            "experience": job.experience or "Unavailable", "posted": job.posted or "Unavailable",
            "arrangement": job.arrangement or "Unavailable", "description": description(job),
            "fit": job.fit, "fitReasons": job.fit_reasons, "fitScore": job.fit_score,
            "skills": job.matched_skills, "firstDiscovered": row["first_discovered"],
            "foundOn": found, "baseline": (job.company, job.job_id) in baseline_ids,
            "closed": False,
            "employment": job.employment or "Full-time (official description)",
            "updated": job.updated or "Unavailable", "verificationEvidence": job.evidence,
        }
    return documents, closed_ids, latest


def sync(store, remote=None, settings=None, dry_run=False, request_token=None):
    documents, closed_ids, status = snapshot(store)
    if remote is None:
        if dry_run:
            return {"status": "dry_run", "jobs": len(documents), "writes": 0}
        settings = settings or config(store.directory)
        remote = Firestore(settings)
    started_reads = getattr(remote, "read_count", 0)
    owner = remote.get("privateConfig", "owner") or {}
    if not isinstance(owner.get("email"), str) or not re.fullmatch(r"[^@\s]+@[^@\s]+", owner["email"]):
        raise StateError("Workspace owner is not configured; an administrator must seed it before sync")
    previous = remote.get("trackerMeta", "status") or {}
    existing = remote.open_jobs() if previous.get("syncSchema") == 1 else remote.all("trackerJobs")
    job_reads = max(1, len(existing))
    writes = 0
    for identifier, record in documents.items():
        if existing.get(identifier) != record:
            if not dry_run:
                remote.put("trackerJobs", identifier, record)
            writes += 1
        existing[identifier] = record
    for identifier, reason in closed_ids.items():
        if identifier in existing and not existing[identifier].get("closed"):
            if not dry_run:
                remote.put("trackerJobs", identifier, dict(existing[identifier], closed=True, archiveReason=reason))
            writes += 1
            existing[identifier] = dict(existing[identifier], closed=True)
    coverage = status["coverage"]
    metadata = {
        "lastRefreshed": (status["latest_run"] or {}).get("finished"),
        "runId": (status["latest_run"] or {}).get("id"),
        "companies": len(coverage),
        "complete": sum(c["status"] == "complete" for c in coverage),
        "limitations": ["{} ({})".format(c["company"], c["status"])
                        for c in coverage if c["status"] != "complete"],
        "refreshState": "idle",
        "syncSchema": 1 if all(type(record.get("closed")) is bool for record in existing.values()) else 0,
    }
    job_writes = writes
    mode = os.getenv("JOB_TRACKER_REFRESH_MODE") or previous.get("refreshMode")
    if mode == "cloud":
        metadata["refreshMode"] = "cloud"
        metadata["manualRefreshUrl"] = "https://github.com/om306316/job-board-data-engineer/actions/workflows/refresh.yml"
        request = remote.get("refreshRequests", "current") or {}
        request_token = request.get("requestedAt") or request_token
    if request_token or previous.get("lastRequest"):
        metadata["lastRequest"] = request_token or previous["lastRequest"]
    if previous != metadata:
        if not dry_run:
            remote.put("trackerMeta", "status", metadata)
        writes += 1
    return {"status": "dry_run" if dry_run else "synced", "jobs": len(documents),
            "writes": writes, "job_writes": job_writes, "job_reads": job_reads,
            "reads": getattr(remote, "read_count", 0) - started_reads}
