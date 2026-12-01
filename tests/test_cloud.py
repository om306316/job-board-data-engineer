import gzip
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

from job_tracker.cloud import export_state, main, record_success, restore_state, schedule_decision
from job_tracker.models import Job, Coverage
from job_tracker.store import Store, StateError


class CloudStateTests(unittest.TestCase):
    def test_chunked_snapshot_preserves_every_table_and_rejects_corruption_or_traversal(self):
        with tempfile.TemporaryDirectory() as temp, patch("job_tracker.cloud.CHUNK_SIZE", 4096):
            root = Path(temp)
            store = Store(root / "source")
            try:
                run = store.start_run()
                job = Job("Example", "one", "Data Engineer II", "https://example.com/one", "India",
                          "Build APIs. " * 200, employment="Full-time", tier="confirmed", verified=True)
                digest = store.save_run(run, [Coverage("Example", "complete", "official", 1, 1, jobs=[job])])
                store.claim(digest)
                store.resolve(digest, "accepted", "private@example.test")
                legacy, chunks = root / "legacy.gz", root / "snapshot"
                export_state(store.directory, legacy)
                export_state(store.directory, chunks, chunked=True)
                manifest = json.loads((chunks / "manifest.json").read_text())
                combined = b"".join((chunks / part["name"]).read_bytes() for part in manifest["parts"])
                self.assertEqual(combined, gzip.decompress(legacy.read_bytes()))
                self.assertNotIn(b"private@example.test", combined)
                restore_state(chunks, root / "restored")
                restored = Store(root / "restored")
                try:
                    self.assertEqual(list(map(tuple, store.db.execute("SELECT * FROM jobs"))),
                                     list(map(tuple, restored.db.execute("SELECT * FROM jobs"))))
                    self.assertEqual(restored.db.execute("SELECT status FROM outbox").fetchone()[0], "accepted")
                    self.assertEqual(restored.db.execute("SELECT COUNT(*) FROM outbox_jobs").fetchone()[0], 1)
                finally:
                    restored.close()
                first = chunks / manifest["parts"][0]["name"]
                original = first.read_bytes()
                first.write_bytes(original[:-1] + bytes([original[-1] ^ 1]))
                with self.assertRaises(StateError):
                    restore_state(chunks, root / "corrupt")
                self.assertFalse((root / "corrupt/tracker.sqlite3").exists())
                first.write_bytes(original)
                manifest["parts"][0]["name"] = "../legacy.gz"
                (chunks / "manifest.json").write_text(json.dumps(manifest))
                with self.assertRaises(StateError):
                    restore_state(chunks, root / "traversal")
                (chunks / "manifest.json").unlink()
                with self.assertRaises(StateError):
                    restore_state(chunks, root / "missing-manifest")
            finally:
                store.close()

    def test_scheduled_backup_skips_only_a_successful_refresh_after_nine_ist_today(self):
        with tempfile.TemporaryDirectory() as temp:
            receipt = Path(temp) / "refresh-success.json"
            current = datetime(2026, 12, 1, 4, 17, tzinfo=timezone.utc)
            self.assertTrue(schedule_decision(receipt, "schedule", current)[0])
            for completed, refresh in (
                ("2026-11-30T18:29:59Z", True),
                ("2026-11-30T23:59:00Z", True),
                ("2026-12-01T03:29:59Z", True),
                ("2026-12-01T03:30:00Z", False),
                ("2026-12-01T04:00:00Z", False),
            ):
                with self.subTest(completed=completed):
                    record_success(receipt, "123", completed, current)
                    self.assertEqual(schedule_decision(receipt, "schedule", current)[0], refresh)
                    self.assertTrue(schedule_decision(receipt, "workflow_dispatch", current)[0])
            record_success(receipt, "123", "2026-12-01T03:30:00Z", current)
            tomorrow = datetime(2026, 12, 2, 3, 30, tzinfo=timezone.utc)
            self.assertTrue(schedule_decision(receipt, "schedule", tomorrow)[0])

    def test_export_scrubs_employer_text_and_refuses_sensitive_application_identity(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = Store(root / "state")
            try:
                job = Job("Example", "1", "Data Engineer II", "https://example.test/1",
                          "India", "Build ETL pipelines; contact synthetic@example.test.", employment="Full-time",
                          tier="confirmed", verified=True)
                store.save_run(store.start_run(), [Coverage("Example","incomplete","official",1,1,
                    ["service error: ?token=synthetic-secret"],[job])], prepare_digest=False)
                self.assertIsNone(store.pending())
                archive = root / "state.gz"
                export_state(store.directory, archive)
                data = gzip.decompress(archive.read_bytes())
                self.assertNotIn(b"synthetic@", data)
                self.assertNotIn(b"synthetic-secret", data)
                self.assertIn(b"[address]", data)
                with store.db:
                    store.db.execute("UPDATE urls SET url='https://example.test/1?access_token=demo'")
                with self.assertRaisesRegex(StateError, "Sensitive job identity"):
                    export_state(store.directory, root / "refused.gz")
                self.assertFalse((root / "refused.gz").exists())
            finally:
                store.close()

    def test_schedule_receipts_fail_explicitly_when_corrupt_or_future(self):
        with tempfile.TemporaryDirectory() as temp:
            receipt = Path(temp) / "refresh-success.json"
            current = datetime(2026, 12, 1, 4, 17, tzinfo=timezone.utc)
            for raw in ("{bad", "null", '{"version":2}', json.dumps({
                "version": 1, "github_run_id": "123", "completed_at": "2026-12-01T04:00:00"}),
                json.dumps({"version": 1, "github_run_id": "123",
                            "completed_at": "2026-12-02T03:30:00Z"})):
                receipt.write_text(raw, encoding="utf-8")
                with self.subTest(raw=raw), self.assertRaises(StateError):
                    schedule_decision(receipt, "schedule", current)
                with self.subTest(raw=raw), self.assertRaises(StateError):
                    schedule_decision(receipt, "workflow_dispatch", current)
            with self.assertRaises(StateError):
                record_success(receipt, "not-a-run-id")
            with self.assertRaisesRegex(StateError, "future"):
                record_success(receipt, "123", "2026-12-01T04:17:01Z", current)
            with self.assertRaises(StateError):
                schedule_decision(receipt, "push", current)

    def test_scheduled_refresh_does_not_run_before_nine_but_manual_refresh_is_explicit(self):
        with tempfile.TemporaryDirectory() as temp:
            receipt = Path(temp) / "refresh-success.json"
            current = datetime(2026, 12, 1, 3, 29, 59, tzinfo=timezone.utc)
            self.assertFalse(schedule_decision(receipt, "schedule", current)[0])
            self.assertTrue(schedule_decision(receipt, "workflow_dispatch", current)[0])

    def test_schedule_cli_writes_the_workflow_decision_without_loading_cloud_auth(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            output, summary = root / "output", root / "summary"
            with patch.dict("os.environ", {"GITHUB_EVENT_NAME": "workflow_dispatch",
                            "GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": str(summary)}), patch(
                    "sys.argv", ["cloud", "schedule-decision", "--receipt", str(root / "missing")]):
                main()
            self.assertEqual(dict(line.split("=", 1) for line in output.read_text(
                encoding="utf-8").splitlines())["refresh"], "true")
            self.assertIn("Manual refresh requested", summary.read_text(encoding="utf-8"))

    def test_roundtrip_preserves_history_and_baseline_without_private_email_receipts(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = Store(root / "original")
            try:
                job = Job("Example","one","Data Engineer II","https://example.com/one","India",
                          "3 years of data engineering experience",employment="Full-time",tier="confirmed",verified=True)
                run = store.start_run()
                digest = store.save_run(run,[Coverage("Example","complete","official",1,1,jobs=[job])])
                store.claim(digest)
                store.resolve(digest,"accepted","private-recipient@example.test")
                with store.db:
                    store.db.execute("UPDATE outbox SET payload=?,error=?",(
                        json.dumps({"to":"private-recipient@example.test"}),"private-recipient@example.test"))
                original = tuple(store.db.execute(
                    "SELECT first_discovered,notified_at,notification_status FROM jobs").fetchone())
                archive = root / "state.gz"
                export_state(store.directory, archive)
                self.assertNotIn(b"private-recipient@example.test", gzip.decompress(archive.read_bytes()))
                self.assertIn("private-recipient",store.db.execute("SELECT receipt FROM outbox").fetchone()[0])
                restore_state(archive,root/"restored")
                restored = Store(root/"restored")
                try:
                    self.assertEqual(original,tuple(restored.db.execute(
                        "SELECT first_discovered,notified_at,notification_status FROM jobs").fetchone()))
                    self.assertEqual(restored.db.execute("SELECT COUNT(*) FROM outbox_jobs").fetchone()[0],1)
                    self.assertEqual(restored.db.execute("SELECT status FROM outbox").fetchone()[0],"accepted")
                    with self.assertRaises(StateError):
                        restore_state(archive,root/"restored")
                finally:
                    restored.close()
            finally:
                store.close()
