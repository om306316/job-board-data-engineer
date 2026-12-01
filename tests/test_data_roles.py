import json
import tempfile
import unittest

from job_tracker.digest import render
from job_tracker.eligibility import evaluate, potential_role
from job_tracker.models import Coverage, Job
from job_tracker.profile import SEARCH_TERMS
from job_tracker.site_sync import snapshot
from job_tracker.store import StateError, Store


def candidate(title="Data Engineer II", identifier="123", duties="Build production data pipelines in Azure."):
    return Job("Example", identifier, title, "https://example.com/job/" + identifier,
               "Bengaluru, India", "3 years of data engineering experience. " + duties,
               employment="Full-time", verified=True, tier="confirmed")


class DataRoleTests(unittest.TestCase):
    def test_domain_and_substantive_adjacent_titles(self):
        for title in ("Data Engineer", "Data-Engineer II", "Databricks Data Engineer",
                      "Azure Data Engineer", "Big Data Engineer", "PySpark Data Engineer",
                      "Data Platform Engineer", "ETL Engineer", "ELT Developer", "Analytics Engineer",
                      "AEP Data Engineer", "Customer Data Platform Developer", "Software Engineer II"):
            with self.subTest(title=title):
                self.assertTrue(potential_role(title))
                self.assertTrue(evaluate(candidate(title)))
        self.assertTrue(evaluate(candidate("Analytics Engineer", duties="Build dimensional models and own production data quality.")))
        self.assertIn("Data Engineer", SEARCH_TERMS)
        self.assertNotIn("SDE2", SEARCH_TERMS)

    def test_non_target_role_and_boilerplate_never_confirm(self):
        for title in ("Data Analyst", "BI Analyst", "Business Analyst", "Data Scientist",
                      "Machine Learning Engineer", "DBA", "Support Engineer", "Data Entry",
                      "Frontend Engineer", "Data Engineer III", "Staff Data Engineer",
                      "Data Architect", "Lead Data Engineer", "Graduate Data Engineer", "Data Engineer I"):
            with self.subTest(title=title):
                self.assertFalse(evaluate(candidate(title)))
        for title in ("Software Engineer", "Backend Engineer", "Full Stack Engineer",
                      "Analytics Engineer", "Data Platform Engineer"):
            role = candidate(title, duties="Build dashboards in SQL. Our company builds data pipelines.")
            self.assertFalse(evaluate(role), title)
            self.assertEqual(role.tier, "excluded")
        self.assertFalse(evaluate(candidate("Software Engineer II", duties=
            "Build checkout services. About us: We build data pipelines for retailers.")))
        self.assertFalse(evaluate(candidate("Software Engineer II", duties=
            "Develop mobile apps. Required qualifications: experience building data pipelines.")))

    def test_complete_requirement_and_conflicting_type_remain_visible(self):
        role = candidate("Data Engineer2")
        role.required_qualifications = "At least 3-6 years of data engineering experience with large-scale ingestion."
        self.assertTrue(evaluate(role))
        self.assertEqual(role.experience, role.required_qualifications)
        role.required_qualifications = "More than 4 years of engineering experience."
        self.assertFalse(evaluate(role))
        for employment in ("not full-time", "part_time"):
            role = candidate()
            role.employment = employment
            self.assertFalse(evaluate(role))

    def test_mixed_preference_does_not_replace_overall_minimum_or_original_wording(self):
        for statement, minimum, eligible in (
            ("Minimum 5 years of data engineering experience required, with 2 years of Databricks preferred.", 5, False),
            ("Minimum 3 years of data engineering experience required, with 5 years of Databricks preferred.", 3, True),
            ("Five years of Databricks experience optional, but at least three years of data engineering required.", 3, True),
            ("Preferred: 5 years of Databricks, but at least three years of data engineering experience.", 3, True),
        ):
            for structured in (True, False):
                with self.subTest(statement=statement, structured=structured):
                    role = candidate()
                    role.description = "Build and operate production ETL pipelines in India."
                    if structured:
                        role.required_qualifications = statement
                    else:
                        role.description += " " + statement
                    self.assertEqual(evaluate(role), eligible)
                    self.assertEqual(role.minimum_experience, minimum)
                    self.assertEqual(role.experience, statement)
                    self.assertEqual(role.tier, "confirmed" if eligible else "excluded")

    def test_leading_preference_does_not_make_its_duration_mandatory(self):
        role = candidate()
        role.required_qualifications = "Preferred: Databricks, with 5 years of data engineering experience."
        self.assertTrue(evaluate(role))
        self.assertIsNone(role.minimum_experience)
        self.assertIsNone(role.experience)

    def test_senior_scope_and_stretch(self):
        role = candidate("Senior Data Engineer")
        role.required_qualifications = "4-8 years of data engineering experience. Preferred Qualifications: 9 years in Spark."
        self.assertTrue(evaluate(role))
        self.assertIn("4-8 years", role.experience)
        self.assertEqual(role.fit, "aligned")
        self.assertIn("Stretch:", " ".join(role.fit_reasons))
        self.assertFalse(evaluate(candidate("Senior Data Engineer", duties="Manage a team of data engineers.")))
        ambiguous = candidate("Senior Data Engineer", duties="Partner with our customers.")
        self.assertFalse(evaluate(ambiguous))
        self.assertEqual(ambiguous.tier, "needs_review")

    def test_review_and_explicit_level_without_years(self):
        role = candidate()
        role.description = "Build ETL pipelines."
        self.assertTrue(evaluate(role))
        self.assertIsNone(role.experience)
        role.title = "Data Engineer"
        self.assertFalse(evaluate(role))
        self.assertEqual(role.tier, "needs_review")
        self.assertIsNone(render([role]))
        for title in ("Analyst", "Associate", "Vice President"):
            bank = candidate(title)
            bank.company = "Goldman Sachs"
            self.assertFalse(evaluate(bank))
            self.assertEqual(bank.tier, "needs_review")
            bank.description = "Prepare investment reports. 3 years of experience."
            self.assertFalse(evaluate(bank))
            self.assertEqual(bank.tier, "excluded")

    def test_eligible_only_in_snapshot_and_pending_membership(self):
        with tempfile.TemporaryDirectory() as directory:
            store = Store(directory)
            try:
                good = candidate()
                bad = candidate("Software Engineer II", "456", "Build checkout services and REST APIs.")
                identifier = store.save_run(store.start_run(), [Coverage(
                    "Example", "complete", "https://example.com", 2, 1, [], [good, bad])])
                self.assertEqual(store.db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 2)
                self.assertEqual([x["jobId"] for x in snapshot(store)[0].values()], ["123"])
                self.assertEqual([row["job_id"] for row in store.db.execute(
                    "SELECT job_id FROM outbox_jobs WHERE digest_id=?", (identifier,))], ["123"])
                with store.db:
                    store.db.execute("UPDATE jobs SET data=? WHERE job_id='123'", (json.dumps(bad.data()),))
                with self.assertRaises(StateError):
                    store.claim(identifier)
                self.assertEqual(store.pending()["status"], "pending")
                self.assertEqual(snapshot(store)[0], {})
            finally:
                store.close()
