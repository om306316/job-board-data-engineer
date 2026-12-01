"""Portable, private cloud state without local email configuration or receipts."""
import argparse
import gzip
import hashlib
import json
import os
import re
import shutil
import sqlite3
import tempfile
from datetime import datetime, time, timedelta, timezone
from pathlib import Path

from .store import StateError, run_lock


CHUNK_SIZE = 8 * 1024 * 1024
MAX_STATE_SIZE = 256 * 1024 * 1024


IST = timezone(timedelta(hours=5, minutes=30))


def receipt_time(value):
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError) as exc:
        raise StateError("Invalid successful-refresh receipt timestamp") from exc
    if parsed.tzinfo is None:
        raise StateError("Successful-refresh receipt timestamp must include a timezone")
    return parsed


def schedule_decision(receipt, event, current=None):
    if event == "workflow_dispatch":
        return True, "Manual refresh requested"
    if event != "schedule":
        raise StateError("Unsupported refresh trigger")
    current = current or datetime.now(timezone.utc)
    if current.tzinfo is None:
        raise StateError("Schedule decision requires a timezone-aware clock")
    local = current.astimezone(IST)
    if local.time() < time(9):
        return False, "Waiting for 09:00 Asia/Kolkata"
    receipt = Path(receipt)
    if not receipt.exists():
        return True, "No durable successful-refresh receipt"
    try:
        value = json.loads(receipt.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StateError("Cannot read successful-refresh receipt") from exc
    if (not isinstance(value, dict) or value.get("version") != 1
            or not re.fullmatch(r"[1-9]\d*", str(value.get("github_run_id", "")))):
        raise StateError("Invalid successful-refresh receipt schema")
    completed = receipt_time(value.get("completed_at"))
    if completed > current + timedelta(minutes=5):
        raise StateError("Successful-refresh receipt is in the future")
    completed = completed.astimezone(IST)
    if completed.date() == local.date() and completed.time() >= time(9):
        return False, "A post-09:00 Asia/Kolkata refresh already succeeded today"
    return True, "No successful post-09:00 Asia/Kolkata refresh today"


def record_success(receipt, run_id, completed=None):
    if not re.fullmatch(r"[1-9]\d*", str(run_id)):
        raise StateError("A valid successful GitHub run ID is required")
    completed = completed or datetime.now(timezone.utc).isoformat()
    parsed = receipt_time(completed)
    receipt = Path(receipt)
    receipt.parent.mkdir(parents=True, exist_ok=True)
    value = {"version": 1, "github_run_id": str(run_id),
             "completed_at": parsed.astimezone(timezone.utc).isoformat()}
    with tempfile.TemporaryDirectory(dir=receipt.parent) as temp:
        staged = Path(temp) / "refresh-success.json"
        staged.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
        staged.replace(receipt)


def export_state(directory, output, chunked=False):
    directory, output = Path(directory), Path(output)
    source = directory / "tracker.sqlite3"
    if not source.is_file():
        raise StateError("Refusing to export missing tracker state")
    output.parent.mkdir(parents=True, exist_ok=True)
    with run_lock(directory):
        with tempfile.TemporaryDirectory(dir=output.parent) as temp:
            clean = Path(temp) / "tracker.sqlite3"
            original, copied = sqlite3.connect(str(source)), sqlite3.connect(str(clean))
            try:
                original.backup(copied)
                copied.execute("UPDATE outbox SET payload='{}',receipt=NULL,error=NULL")
                copied.commit()
                copied.execute("PRAGMA journal_mode=DELETE")
                copied.execute("VACUUM")
                if copied.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise StateError("Cloud state integrity check failed")
            finally:
                original.close()
                copied.close()
            if chunked:
                output.mkdir(exist_ok=True)
                parts, total, digest = [], 0, hashlib.sha256()
                with clean.open("rb") as reader:
                    while True:
                        chunk = reader.read(CHUNK_SIZE)
                        if not chunk:
                            break
                        total += len(chunk)
                        if total > MAX_STATE_SIZE:
                            raise StateError("Cloud state exceeds 256 MiB safety limit")
                        name = "part-{:03d}.bin".format(len(parts))
                        staged = Path(temp) / name
                        staged.write_bytes(chunk)
                        digest.update(chunk)
                        parts.append({"name": name, "size": len(chunk),
                                      "sha256": hashlib.sha256(chunk).hexdigest()})
                for part in parts:
                    (Path(temp) / part["name"]).replace(output / part["name"])
                manifest = Path(temp) / "manifest.json"
                manifest.write_text(json.dumps({"version": 1, "size": total,
                    "sha256": digest.hexdigest(), "parts": parts}, indent=2) + "\n", encoding="utf-8")
                manifest.replace(output / "manifest.json")
                return
            compressed = Path(temp) / "state.gz"
            with clean.open("rb") as reader, compressed.open("wb") as target:
                with gzip.GzipFile(filename="", mode="wb", fileobj=target, mtime=0) as writer:
                    shutil.copyfileobj(reader, writer)
            compressed.replace(output)


def restore_chunks(source, writer):
    try:
        manifest = json.loads((source / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise StateError("Cannot read cloud snapshot manifest") from exc
    if (not isinstance(manifest, dict) or type(manifest.get("version")) is not int
            or manifest["version"] != 1 or type(manifest.get("size")) is not int
            or not 0 < manifest["size"] <= MAX_STATE_SIZE
            or not isinstance(manifest.get("parts"), list)
            or not 0 < len(manifest["parts"]) <= MAX_STATE_SIZE // CHUNK_SIZE):
        raise StateError("Invalid cloud snapshot manifest")
    total, digest = 0, hashlib.sha256()
    for index, part in enumerate(manifest["parts"]):
        if (not isinstance(part, dict) or part.get("name") != "part-{:03d}.bin".format(index)
                or type(part.get("size")) is not int or not 0 < part["size"] <= CHUNK_SIZE):
            raise StateError("Invalid cloud snapshot part")
        try:
            with (source / part["name"]).open("rb") as reader:
                chunk = reader.read(CHUNK_SIZE + 1)
        except OSError as exc:
            raise StateError("Cannot read cloud snapshot part") from exc
        if len(chunk) != part["size"] or hashlib.sha256(chunk).hexdigest() != part.get("sha256"):
            raise StateError("Cloud snapshot part integrity check failed")
        total += len(chunk)
        digest.update(chunk)
        writer.write(chunk)
    if total != manifest["size"] or digest.hexdigest() != manifest.get("sha256"):
        raise StateError("Cloud snapshot integrity check failed")


def restore_state(source, directory):
    source = Path(source)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    target = directory / "tracker.sqlite3"
    if target.exists():
        raise StateError("Refusing to replace existing tracker state")
    with run_lock(directory):
        with tempfile.TemporaryDirectory(dir=directory) as temp:
            restored = Path(temp) / "tracker.sqlite3"
            size = 0
            with restored.open("wb") as writer:
                if source.is_dir():
                    restore_chunks(source, writer)
                else:
                    with gzip.open(source, "rb") as reader:
                        while True:
                            chunk = reader.read(1024 * 1024)
                            if not chunk:
                                break
                            size += len(chunk)
                            if size > MAX_STATE_SIZE:
                                raise StateError("Cloud state exceeds 256 MiB safety limit")
                            writer.write(chunk)
            database = sqlite3.connect(str(restored))
            try:
                if database.execute("PRAGMA quick_check").fetchone()[0] != "ok":
                    raise StateError("Cloud state integrity check failed")
                if database.execute("SELECT COUNT(*) FROM jobs").fetchone()[0] == 0:
                    raise StateError("Cloud state is missing jobs")
            finally:
                database.close()
            restored.replace(target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    export = commands.add_parser("export")
    export.add_argument("--state-dir", required=True)
    export.add_argument("--output", required=True)
    export.add_argument("--chunked", action="store_true",
                        help="Write a checksummed, Git-delta-friendly snapshot directory")
    restore = commands.add_parser("restore")
    restore.add_argument("--state-dir", required=True)
    restore.add_argument("--input", required=True)
    decision = commands.add_parser("schedule-decision")
    decision.add_argument("--receipt", required=True)
    decision.add_argument("--event", default=os.getenv("GITHUB_EVENT_NAME"))
    decision.add_argument("--output", default=os.getenv("GITHUB_OUTPUT"))
    success = commands.add_parser("record-success")
    success.add_argument("--receipt", required=True)
    success.add_argument("--run-id", required=True)
    success.add_argument("--completed-at")
    args = parser.parse_args()
    if args.command == "export":
        export_state(args.state_dir, args.output, chunked=args.chunked)
    elif args.command == "restore":
        restore_state(args.input, args.state_dir)
    elif args.command == "record-success":
        record_success(args.receipt, args.run_id, args.completed_at)
    else:
        refresh, reason = schedule_decision(args.receipt, args.event)
        if args.output:
            with Path(args.output).open("a", encoding="utf-8") as output:
                output.write("refresh={}\n".format(str(refresh).lower()))
        summary = os.getenv("GITHUB_STEP_SUMMARY")
        if summary:
            with Path(summary).open("a", encoding="utf-8") as output:
                output.write("## Daily refresh decision\n\n" + reason + ".\n\n")
        print(json.dumps({"refresh": refresh, "reason": reason, "event": args.event,
                          "cron": os.getenv("JOB_TRACKER_CRON") or None}))


if __name__ == "__main__":
    main()
