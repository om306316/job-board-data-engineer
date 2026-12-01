import csv
import hashlib
import html
import json
import os
import subprocess
from datetime import datetime
from pathlib import Path

from .digest import description, rank, render
from .models import Job, canonical, now
from .store import StateError


def outlook(request, directory):
    path = Path(directory) / "outlook-request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    try:
        result = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-File",
             str(Path(__file__).with_name("outlook.ps1")), "-Request", str(path.resolve())],
            capture_output=True, text=True, timeout=180, check=True)
        return json.loads(result.stdout)
    except subprocess.CalledProcessError as exc:
        raise StateError("Outlook outcome unverified: " + exc.stderr.strip()) from exc
    except (subprocess.SubprocessError, ValueError) as exc:
        raise StateError("Outlook outcome unverified: " + str(exc)) from exc
    finally:
        path.unlink(missing_ok=True)


def configuration(directory):
    path = Path(directory) / "delivery-config.json"
    try:
        config = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    except ValueError as exc:
        raise StateError("Invalid local delivery-config.json: " + str(exc)) from exc
    if not isinstance(config, dict):
        raise StateError("delivery-config.json must be an object")
    for field in ("sender", "recipient"):
        config[field] = os.getenv("JOB_TRACKER_" + field.upper()) or config.get(field)
        value = config[field]
        if (not isinstance(value, str) or value.count("@") != 1 or not all(value.split("@"))
                or any(c.isspace() or c in "<>,;\"'" for c in value)):
            raise StateError("Set one email address in JOB_TRACKER_{} or local delivery-config.json".format(
                field.upper()))
    return config


def prepare(store, pending, config):
    identifier = pending["id"]
    payload = json.loads(pending["payload"])
    jobs = [Job(**json.loads(row["data"])) for row in store.db.execute(
        """SELECT j.data FROM jobs j JOIN outbox_jobs o
           ON j.company=o.company AND j.job_id=o.job_id
           WHERE o.digest_id=? AND j.eligible=1 AND j.notification_status='pending'""", (identifier,))]
    if not jobs or len(jobs) != payload["job_count"]:
        raise StateError("Pending digest membership changed; refresh sources before delivery")
    jobs.sort(key=rank)
    payload = render(jobs)
    date = datetime.strptime(payload["date"], "%Y-%m-%d").strftime("%d %b %Y")
    subject = "New SDE2 Job Openings in India \u2013 {} \u2013 {} Jobs".format(date, len(jobs))
    coverage = json.loads(pending["payload"])["coverage"]
    limited = ["{} ({})".format(c["company"], c["status"])
               for c in coverage if c["status"] != "complete"]
    note = "<p>Portal coverage: {}. Incomplete/failed portals retry next run.</p>".format(
        html.escape(", ".join(limited) or "All monitored portals complete"))
    body = payload["body"]["content"]
    position = body.index("<h3>")
    body = body[:position] + note + body[position:]
    folder = store.directory / "deliveries" / identifier
    folder.mkdir(parents=True, exist_ok=True)
    csv_path = folder / "openings.csv"
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.writer(handle)
        writer.writerow(["Company", "Job Title", "Location", "Experience", "Posted Date",
                         "Job ID", "Apply Link", "Work Arrangement", "Role and Technology"])
        for job in jobs:
            values = [job.company, job.title, job.location, job.experience, job.posted,
                      job.job_id, canonical(job.url), job.arrangement, description(job)]
            writer.writerow([csv_safe(v) for v in values])
    html_path = folder / "digest.html"
    html_path.write_text(body, encoding="utf-8")
    request = dict(action="send", sender=config["sender"], recipient=config["recipient"],
                   subject=subject, token=identifier, since=now(),
                   csv=str(csv_path.resolve()), html=str(html_path.resolve()),
                   sha256=hashlib.sha256(csv_path.read_bytes()).hexdigest())
    return request


def csv_safe(value):
    value = str(value) if value else "Unavailable"
    return "'" + value if value.lstrip().startswith(("=", "+", "-", "@")) else value


def reconcile(store, transport=outlook):
    rows = store.db.execute("SELECT id,payload FROM outbox WHERE status='uncertain'").fetchall()
    for row in rows:
        request = json.loads(row["payload"]).get("outlook_request")
        if not request:
            raise StateError("Uncertain delivery needs manual reconciliation: " + row["id"])
        request["action"] = "check"
        receipt = transport(request, store.directory)
        if receipt.get("verified") and receipt.get("entry_id"):
            store.resolve(row["id"], "accepted", json.dumps(receipt))
        else:
            raise StateError("Send still unverified; reserved without automatic resend: " + row["id"])


def deliver(store, config, dry_run=False, transport=outlook):
    pending = store.pending()
    if not pending:
        return {"delivery": "no_new_jobs", "job_count": 0}
    request = prepare(store, pending, config)
    count = json.loads(pending["payload"])["job_count"]
    if dry_run:
        return {"delivery": "dry_run", "job_count": count, "subject": request["subject"]}
    path = store.directory / "deliveries" / pending["id"] / "request.json"
    path.write_text(json.dumps(request), encoding="utf-8")
    payload = json.loads(pending["payload"])
    payload["outlook_request"] = request
    with store.db:
        store.db.execute("UPDATE outbox SET payload=? WHERE id=?",
                         (json.dumps(payload), pending["id"]))
    store.claim(pending["id"])
    try:
        receipt = transport(request, store.directory)
    except (StateError, OSError):
        store.resolve(pending["id"], "uncertain")
        raise
    if not receipt.get("verified") or not receipt.get("entry_id"):
        outcome = "not-accepted" if receipt.get("definitely_not_submitted") else "uncertain"
        store.resolve(pending["id"], outcome)
        raise StateError("Message not verified in Sent Items: " + receipt.get(
            "error", "reconcile before retrying"))
    store.resolve(pending["id"], "accepted", json.dumps(receipt))
    return {"delivery": "verified_sent", "job_count": count, "receipt": receipt}
