import argparse
import json
import os
import sqlite3
import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from .companies import COMPANIES
from .models import now
from .sources import Http, collect
from .store import StateError, Store, run_lock
from .privacy import public_fields, public_text


def atomic_write(path, content):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    try:
        with temporary.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(str(temporary), str(path))
    finally:
        if temporary.exists():
            temporary.unlink()


def connector_payload(payload, recipient=None):
    result = {"subject": payload["subject"], "body": payload["body"]["content"],
              "contentType": "HTML"}
    if recipient:
        result["to"] = [recipient]
    return result


def export_pending(store):
    atomic_write(store.directory / "needs-review.json", json.dumps(
        {"tier": "needs_review", "email_eligible": False, "jobs": store.needs_review()},
        indent=2, ensure_ascii=False))
    row = store.pending()
    paths = [store.directory / "pending-digest.json", store.directory / "pending-digest.html"]
    if not row:
        for path in paths:
            path.unlink(missing_ok=True)
        return None
    payload = json.loads(row["payload"])
    payload["delivery_status"] = row["status"]
    payload["mail_connector_arguments"] = connector_payload(payload, os.getenv("JOB_TRACKER_RECIPIENT"))
    atomic_write(paths[0], json.dumps(payload, indent=2, ensure_ascii=False))
    atomic_write(paths[1], payload["body"]["content"])
    return payload


def measured_collect(company, timeout, max_pages):
    attempted = now()
    started = time.monotonic()
    http = Http(company, timeout)
    coverage = collect(company, timeout, max_pages, http=http)
    coverage.attempted_at = attempted
    return coverage, {"company": company.name, "seconds": round(time.monotonic() - started, 3),
                      "http_attempts": http.request_count, "wait_seconds": round(http.wait_seconds, 3)}


def execute_run(store, args):
    identifier = store.start_run()
    coverages, profile = [], []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {pool.submit(measured_collect, company, args.timeout, args.max_pages): company
                   for company in COMPANIES}
        for future in as_completed(futures):
            coverage, timing = future.result()
            profile.append(timing)
            coverages.append(coverage)
            print("{}: {} ({} listings, {} confirmed, {} needs review){}".format(
                coverage.company, coverage.status, coverage.seen, coverage.eligible, coverage.needs_review,
                ": " + "; ".join(public_text(e) for e in coverage.errors[:2]) if coverage.errors else ""), file=sys.stderr)
    coverages.sort(key=lambda c: c.company)
    site_only = args.command == "refresh-sync"
    digest_id = store.save_run(identifier, coverages, prepare_digest=not site_only)
    status = store.status()
    atomic_write(store.directory / "latest-coverage.json", json.dumps(public_fields(
        {k: status[k] for k in ("latest_run", "coverage")}), indent=2, ensure_ascii=False))
    atomic_write(store.directory / "latest-profile.json", json.dumps(profile, indent=2))
    if not site_only:
        export_pending(store)
    return {"run_id": identifier, "companies_checked": len(coverages),
            "complete": sum(c.status == "complete" for c in coverages),
            "incomplete": sum(c.status == "incomplete" for c in coverages),
            "failed": sum(c.status == "failed" for c in coverages),
            "eligible": sum(c.eligible for c in coverages),
            "needs_review": sum(c.needs_review for c in coverages), "pending_digest": digest_id,
            "profile": sorted(profile, key=lambda row: -row["seconds"])}


def daily_sinks(store, config, dry_run):
    from .delivery import deliver, reconcile
    from .site_sync import sync
    result = {}
    for name in ("site", "email"):
        try:
            if name == "site":
                result[name] = sync(store, dry_run=dry_run)
            else:
                if config is None:
                    raise StateError("Email not configured: set local sender and recipient")
                if not dry_run:
                    reconcile(store)
                result[name] = deliver(store, config, dry_run=dry_run)
        except (StateError, OSError, ValueError, TypeError, KeyError) as exc:
            result[name] = {"status": "failed", "error": str(exc)}
            print("{} sink failed: {}".format(name, exc), file=sys.stderr)
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description="Official-source India Data Engineer Job Radar.")
    parser.add_argument("--state-dir", default=".tracker", help="Persistent local state directory")
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("run", "claim", "daily", "worker", "refresh-sync"):
        command = commands.add_parser(name)
        command.add_argument("--workers", type=int, default=6)
        command.add_argument("--timeout", type=int, default=20)
        command.add_argument("--max-pages", type=int, default=100,
                             help="Generic portal safety bound; reaching it is incomplete coverage")
        if name == "daily":
            command.add_argument("--dry-run", action="store_true", help="Refresh all sources but never send")
        if name == "worker":
            command.add_argument("--once", action="store_true", help="Process at most one queued refresh")
            command.add_argument("--poll-seconds", type=int, default=60)
    sync_parser = commands.add_parser("sync", help="Sync the persisted confirmed snapshot, never send email")
    sync_parser.add_argument("--dry-run", action="store_true")
    commands.add_parser("status")
    report = commands.add_parser("coverage-report", help="Write read-only per-employer/source reports; no collection or email")
    report.add_argument("--state-dir", default=argparse.SUPPRESS)
    report.add_argument("--output-dir", required=True, type=Path)
    report.add_argument("--catalog-only", action="store_true", help="Report configured mappings only, with no claimed observations")
    commands.add_parser("export", help="Export pending digest, never send it")
    resolve = commands.add_parser("resolve", help="Record actual connector outcome, never send")
    resolve.add_argument("digest_id")
    resolve.add_argument("--outcome", choices=("accepted", "not-accepted", "uncertain"), required=True)
    resolve.add_argument("--receipt", help="Actual provider receipt/reference; required for accepted")
    args = parser.parse_args(argv)
    if args.command in ("run", "claim", "daily", "worker", "refresh-sync") and not (
            1 <= args.workers <= 12 and args.timeout > 0 and args.max_pages > 0):
        parser.error("workers must be 1-12; timeout and max-pages must be positive")
    if args.command == "worker" and args.poll_seconds < 30:
        parser.error("worker polling must be at least 30 seconds to conserve free-plan reads")
    store = None
    try:
        if args.command == "coverage-report":
            from .coverage_report import build_report, markdown
            report = build_report(None if args.catalog_only else args.state_dir)
            atomic_write(args.output_dir / "coverage.json", json.dumps(report, ensure_ascii=False, indent=2))
            atomic_write(args.output_dir / "coverage.md", markdown(report))
            if not args.catalog_only and report["configured_sources"] != report["observed_sources"]:
                raise StateError("Coverage report written, but not every configured source returned an outcome")
            return 0
        if args.command == "worker":
            from .site_sync import Firestore, config, sync
            remote = Firestore(config(args.state_dir))
            while True:
                request = remote.get("refreshRequests", "current") or {}
                status = remote.get("trackerMeta", "status") or {}
                token = request.get("requestedAt")
                if token and token != status.get("lastRequest"):
                    with run_lock(args.state_dir):
                        store = Store(args.state_dir)
                        store.recover()
                        remote.put("trackerMeta", "status", dict(status, refreshState="running"))
                        try:
                            execute_run(store, args)
                            print(json.dumps(sync(store, remote, request_token=token)))
                        except (StateError, sqlite3.Error, OSError):
                            remote.put("trackerMeta", "status", dict(
                                status, refreshState="failed", lastRequest=token))
                            raise
                        store.close()
                        store = None
                if args.once:
                    return 0
                time.sleep(args.poll_seconds)
        with run_lock(args.state_dir):
            store = Store(args.state_dir)
            store.recover()
            if args.command == "refresh-sync":
                from .site_sync import sync
                result = execute_run(store, args)
                if result["failed"] and result["failed"] == result["companies_checked"]:
                    raise StateError("All sources failed; retaining state without recording refresh success")
                result["site"] = sync(store)
                result["idempotency_check"] = sync(store)
                if result["idempotency_check"]["writes"] != 0:
                    raise StateError("Identical cloud snapshot unexpectedly changed site documents")
                print(json.dumps(result, indent=2))
                return 2 if result["failed"] or result["incomplete"] else 0
            if args.command == "daily":
                from .delivery import configuration
                try:
                    config = configuration(store.directory)
                except StateError:
                    config = None
                result = execute_run(store, args)
                result["sinks"] = daily_sinks(store, config, args.dry_run)
                export_pending(store)
                print(json.dumps(result, indent=2))
                if any(sink.get("status") == "failed" for sink in result["sinks"].values()):
                    return 1
                return 2 if result["failed"] or result["incomplete"] else 0
            if args.command == "sync":
                from .site_sync import sync
                print(json.dumps(sync(store, dry_run=args.dry_run), indent=2))
            if args.command == "run":
                result = execute_run(store, args)
                print(json.dumps(result, indent=2))
                return 2 if result["failed"] or result["incomplete"] else 0
            if args.command == "status":
                print(json.dumps(store.status(), indent=2, ensure_ascii=False))
            elif args.command == "export":
                print(json.dumps(export_pending(store), indent=2, ensure_ascii=False))
            elif args.command == "claim":
                recipient = os.getenv("JOB_TRACKER_RECIPIENT")
                if not recipient or "\n" in recipient or "\r" in recipient:
                    raise StateError("Set JOB_TRACKER_RECIPIENT locally before claiming; no recipient was configured")
                # Refresh all companies immediately before handoff; a stale export is
                # never permission to send, and uncertain/accepted jobs stay reserved.
                execute_run(store, args)
                pending = store.pending()
                if not pending:
                    print("null")
                else:
                    payload = store.claim(pending["id"])
                    payload["mail_connector_arguments"] = connector_payload(payload, recipient)
                    payload["delivery_status"] = "sending"
                    export_pending(store)
                    print(json.dumps(payload, indent=2, ensure_ascii=False))
            elif args.command == "resolve":
                store.resolve(args.digest_id, args.outcome, args.receipt)
                export_pending(store)
                print(json.dumps({"digest_id": args.digest_id, "outcome": args.outcome}))
    except (StateError, sqlite3.Error, OSError) as exc:
        print("Tracker error: " + public_text(str(exc)), file=sys.stderr)
        return 1
    finally:
        if store is not None:
            store.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
