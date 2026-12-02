import json
import tempfile
import unittest
from pathlib import Path

from job_tracker.__main__ import main
from job_tracker.companies import COMPANIES
from job_tracker.coverage_report import build_report, markdown
from job_tracker.models import Coverage, Job
from job_tracker.store import StateError, Store


class CoverageReportTests(unittest.TestCase):
    def test_catalog_only_has_no_observations_and_preserves_every_alias_and_extra(self):
        roster = json.loads(Path(__file__).with_name("employer_roster.json").read_text())
        report = build_report()
        names = [e["name"] for e in report["employers"] if e["requested"]]
        self.assertCountEqual(names, roster["requested"])
        self.assertEqual(len(names), len(set(names)))
        self.assertEqual({s for e in report["employers"] for s in e["sources"]}, {c.name for c in COMPANIES})
        employers = {e["name"]: e for e in report["employers"]}
        for name in roster["additional"]:
            self.assertEqual(employers[name]["sources"], [name])
            self.assertFalse(employers[name]["requested"])
            self.assertEqual(employers[name]["status"], "not_attempted")
        self.assertTrue(all(s["status"] == "not_attempted" and s["inventory_count"] is None
                            and s["newly_verified"] is None for s in report["sources"]))
        self.assertIn("no collection has been run", markdown(report))

    def test_read_only_command_separates_retained_verified_new_review_and_partial_board(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            store = Store(root / "state")
            try:
                def de(identifier):
                    return Job("Deloitte India", identifier, "Data Engineer II", "https://example.test/" + identifier,
                               "Bengaluru, India", "Build production data pipelines.", employment="Full-time",
                               verified=True, tier="confirmed")
                store.save_run(store.start_run(), [Coverage("Deloitte India","complete","official",2,2,
                                                            jobs=[de("old"), de("repeat")])], prepare_digest=False)
                observations = [Coverage(c.name,"complete",c.career_url,inventory_count=0,
                                         attempted_at="2026-12-01T04:00:00+00:00") for c in COMPANIES]
                by_name = {c.company:c for c in observations}
                india, usi = by_name["Deloitte India"], by_name["Deloitte USI"]
                india.status, india.inventory_count, india.seen, india.eligible = "incomplete", None, 4, 2
                review = de("review")
                review.tier = "needs_review"
                india.needs_review, india.jobs = 1, [de("repeat"), de("new"), review]
                india.errors = ["partial page; support@example.test ?token=secret-demo"]
                usi.status, usi.inventory_count, usi.errors = "failed", None, ["HTTP 429"]
                store.save_run(store.start_run(), observations, prepare_digest=False)
                self.assertEqual(main(["coverage-report","--state-dir",str(store.directory),
                                       "--output-dir",str(root/"reports")]), 0)
                report = json.loads((root/"reports"/"coverage.json").read_text(encoding="utf-8"))
                self.assertEqual(report["observed_sources"], len(COMPANIES))
                employer = next(x for x in report["employers"] if x["name"] == "Deloitte")
                self.assertEqual(employer["sources"], ["Deloitte India", "Deloitte USI"])
                self.assertEqual(employer["status"], "incomplete")
                self.assertIsNone(employer["inventory_count"])
                self.assertEqual([employer[k] for k in ("newly_verified","new_discoveries",
                                                        "retained_older_verified","review_candidates")], [2,1,1,1])
                for content in [json.dumps(report), (root/"reports"/"coverage.md").read_text(encoding="utf-8")]:
                    self.assertNotIn("support@example", content)
                    self.assertNotIn("secret-demo", content)
                    self.assertNotIn("production data pipelines", content)
                    self.assertIn("HTTP 429", content)
                self.assertIsNone(store.pending())
                store.start_run()
                with self.assertRaisesRegex(StateError, "did not finish"):
                    build_report(store.directory)
            finally:
                store.close()
