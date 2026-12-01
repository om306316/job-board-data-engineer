import json
import tempfile
import unittest

from job_tracker.digest import render
from job_tracker.eligibility import evaluate, potential_role
from job_tracker.models import Coverage, Job
from job_tracker.profile import score
from job_tracker.site_sync import snapshot
from job_tracker.store import StateError, Store


def candidate(title="Software Engineer II", identifier="123"):
    return Job("Example", identifier, title, "https://example.com/job/" + identifier,
               "Bengaluru, India", "3 years of software development experience. Build backend APIs.",
               employment="Full-time", verified=True, tier="confirmed")


class DataRoleTests(unittest.TestCase):
    def test_title_exclusion_applies_before_confirmation_review_ranking_and_digest(self):
        for title in ("Data Engineer", "Senior Data Engineer", "Data-Engineer II",
                      "Software Engineer II, Data Engineering"):
            with self.subTest(title=title):
                job = candidate(title)
                self.assertFalse(potential_role(title))
                self.assertFalse(evaluate(job))
                self.assertEqual(job.tier, "excluded")
                score(job)
                self.assertEqual((job.fit_score, job.matched_skills), (0, []))
                self.assertIsNone(render([job]))
        allowed = candidate("Software Engineer II, Data Platform")
        allowed.description += " Collaborate with data engineers."
        self.assertTrue(evaluate(allowed))
        self.assertEqual(render([candidate("Data Engineer"), allowed])["job_count"], 1)

    def test_cached_matches_leave_history_but_not_current_snapshot_or_outbox(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            try:
                run = store.start_run()
                identifier = store.save_run(run, [Coverage(
                    "Example", "complete", "https://example.com", 2, 2, [],
                    [candidate("Data Engineer"), candidate(identifier="456")])])
                self.assertEqual(store.db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 2)
                self.assertEqual([row["job_id"] for row in store.db.execute(
                    "SELECT job_id FROM jobs WHERE eligible=1")], ["456"])
                documents, _, _ = snapshot(store)
                self.assertEqual([value["jobId"] for value in documents.values()], ["456"])
                self.assertEqual([row["job_id"] for row in store.db.execute(
                    "SELECT job_id FROM outbox_jobs WHERE digest_id=?", (identifier,))], ["456"])
            finally:
                store.close()

    def test_legacy_pending_digest_cannot_send_newly_excluded_roles(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            try:
                identifier = store.save_run(store.start_run(), [Coverage(
                    "Example", "complete", "https://example.com", 1, 1, [], [candidate()])])
                with store.db:
                    store.db.execute("UPDATE jobs SET data=?", (json.dumps(candidate("Data Engineer").data()),))
                with self.assertRaisesRegex(StateError, "excluded Data Engineer"):
                    store.claim(identifier)
                self.assertEqual(store.pending()["status"], "pending")
            finally:
                store.close()


if __name__ == "__main__":
    unittest.main()
