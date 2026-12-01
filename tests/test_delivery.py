import tempfile
import unittest
from pathlib import Path

from job_tracker.delivery import deliver, reconcile
from job_tracker.models import Coverage, Job
from job_tracker.store import StateError, Store


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(self.temp.name)
        self.config = {"sender": "sender@example.com", "recipient": "recipient@example.com"}

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def save(self, *ids):
        jobs = [Job("Example", i, "Data Engineer II", "https://example.com/" + i,
                    "India", "3 years. Build production data pipelines.", employment="Full-time",
                    verified=True, tier="confirmed") for i in ids]
        run = self.store.start_run()
        return self.store.save_run(run, [Coverage("Example", "complete", "official",
                                                  len(jobs), len(jobs), jobs=jobs)])

    def test_sent_rows_not_repeated_but_new_id_is_new(self):
        self.save("old")
        deliver(self.store, self.config, transport=lambda *_: {"verified": True, "entry_id": "receipt"})
        self.save("old", "new")
        result = deliver(self.store, self.config, dry_run=True)
        self.assertEqual(result["job_count"], 1)
        rows = list(self.store.db.execute("SELECT job_id,notified_at FROM jobs ORDER BY job_id"))
        self.assertIsNone(rows[0]["notified_at"])
        self.assertIsNotNone(rows[1]["notified_at"])

    def test_unverified_send_is_reserved_and_reconciled_without_resend(self):
        identifier = self.save("old")
        with self.assertRaises(StateError):
            deliver(self.store, self.config, transport=lambda *_: {"verified": False})
        self.assertIsNone(self.store.db.execute("SELECT notified_at FROM jobs").fetchone()[0])
        self.assertEqual(self.store.db.execute("SELECT status FROM outbox WHERE id=?",
                                               (identifier,)).fetchone()[0], "uncertain")
        actions = []
        def verify(request, _):
            actions.append(request["action"])
            return {"verified": True, "entry_id": "found-later"}
        reconcile(self.store, transport=verify)
        self.assertEqual(actions, ["check"])
        self.assertIsNotNone(self.store.db.execute("SELECT notified_at FROM jobs").fetchone()[0])
        self.save("old")
        self.assertEqual(deliver(self.store, self.config)["delivery"], "no_new_jobs")

    def test_no_new_jobs_never_calls_transport(self):
        self.assertEqual(deliver(self.store, self.config,
                                transport=lambda *_: self.fail("unexpected send"))["job_count"], 0)

    def test_pending_from_before_latest_cloud_run_cannot_be_sent(self):
        identifier = self.save("old")
        self.store.save_run(self.store.start_run(), [Coverage("Example","failed","official")], prepare_digest=False)
        with self.assertRaisesRegex(StateError, "stale"):
            deliver(self.store, self.config, transport=lambda *_: self.fail("unexpected send"))
        with self.assertRaisesRegex(StateError, "stale"):
            self.store.claim(identifier)
        self.assertEqual(self.store.pending()["status"], "pending")

    def test_dry_run_creates_csv_without_claim_or_send(self):
        self.save("old")
        result = deliver(self.store, self.config, dry_run=True,
                         transport=lambda *_: self.fail("unexpected send"))
        self.assertEqual(result["job_count"], 1)
        self.assertRegex(result["subject"], r"^New Data Engineer Job Openings in India - \d{4}-\d{2}-\d{2} - 1$")
        self.assertIsNotNone(self.store.pending())
        csvs = list(Path(self.temp.name).glob("deliveries/*/openings.csv"))
        self.assertEqual(len(csvs), 1)
        self.assertIn("Data Engineer II", csvs[0].read_text(encoding="utf-8-sig"))

    def test_transport_exception_is_not_marked_notified(self):
        self.save("old")
        def broken(*_):
            raise StateError("Transport timed out")
        with self.assertRaises(StateError):
            deliver(self.store, self.config, transport=broken)
        self.assertIsNone(self.store.pending())
        self.assertEqual(self.store.db.execute("SELECT notification_status FROM jobs").fetchone()[0],
                         "uncertain")
        self.assertIsNone(self.store.db.execute("SELECT notified_at FROM jobs").fetchone()[0])

    def test_unverified_reconciliation_never_sends_or_marks_accepted(self):
        self.save("old")
        with self.assertRaises(StateError):
            deliver(self.store, self.config, transport=lambda *_: {"verified": False})
        actions = []
        def missing(request, _):
            actions.append(request["action"])
            return {"verified": False}
        with self.assertRaises(StateError):
            reconcile(self.store, transport=missing)
        self.assertEqual(actions, ["check"])
        self.assertIsNone(self.store.db.execute("SELECT notified_at FROM jobs").fetchone()[0])

    def test_definite_pre_send_failure_can_retry_only_after_source_refresh(self):
        self.save("old")
        with self.assertRaises(StateError):
            deliver(self.store, self.config, transport=lambda *_: {
                "verified": False, "definitely_not_submitted": True, "error": "Account missing"})
        self.assertEqual(self.store.db.execute("SELECT notification_status FROM jobs").fetchone()[0],
                         "failed")
        self.assertIsNone(self.store.pending())
        self.save("old")
        self.assertEqual(deliver(self.store, self.config, dry_run=True)["job_count"], 1)
