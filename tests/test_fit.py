import unittest
from job_tracker.models import Job
from job_tracker.eligibility import evaluate
from job_tracker.profile import score, classify
from job_tracker.digest import render


class FitTests(unittest.TestCase):
    def candidate(self, **kw):
        data = dict(company="Example", job_id="1", title="Data Engineer",
                    url="https://example.com/1", location="India",
                    description="Build ETL pipelines in Azure Data Factory using Databricks, SQL and Python.",
                    employment="Full-time", required_qualifications="3 years of data engineering experience.",
                    verified=True, tier="confirmed", minimum_experience=3)
        data.update(kw)
        candidate = Job(**data)
        score(candidate)
        classify(candidate)
        return candidate

    def test_strong_requires_compute_platform_pipeline_score_and_experience(self):
        self.assertEqual(self.candidate().fit, "strong")
        for kwargs in ({"minimum_experience":4}, {"minimum_experience":None},
                       {"verified":False},
                       {"description":"Java Python REST APIs SQL microservices Kubernetes CI/CD"},
                       {"required_qualifications":"Must know Snowflake and dbt."}):
            self.assertEqual(self.candidate(**kwargs).fit, "aligned")
        self.assertEqual(self.candidate(tier="needs_review").fit, "review")

    def test_gaps_and_listed_tools_are_not_claimed_as_experience(self):
        gap = self.candidate(required_qualifications="3 years experience. Required: AWS, Snowflake and dbt.")
        self.assertIn("Required but not evidenced by profile: AWS, Snowflake, dbt", gap.fit_reasons)
        role = self.candidate(description="Build ETL pipelines in Azure Data Factory, SQL, Databricks and Microsoft Fabric. "
                              "Preferred qualifications: deep Kafka experience.")
        self.assertEqual(role.fit, "strong")
        self.assertTrue(any("advanced features are not evidenced" in r for r in role.fit_reasons))
        self.assertEqual(self.candidate(required_qualifications="Must know SQL and AWS or GCP.").fit, "aligned")
        self.assertEqual(self.candidate(required_qualifications="Must know SQL and Azure or AWS.").fit, "strong")

    def test_email_has_only_requested_groups_and_each_id_once(self):
        jobs = [self.candidate(posted="2026-12-01"), self.candidate(job_id="2"),
                self.candidate(job_id="3", required_qualifications="4 years of experience.")]
        payload = render(jobs, "2026-12-01", {("Example","1"):"2026-11-30T18:31:00Z"})
        self.assertEqual(payload["subject"], "New Data Engineer Job Openings in India - 2026-12-01 - 3")
        body = payload["body"]["content"]
        import re
        self.assertEqual(re.findall(r"<h[23]>(.*?)</h[23]>", body),
                         ["New openings for today", "Strong fits", "Other openings aligning"])
        for i in ("1", "2", "3"):
            self.assertEqual(body.count("<td>" + i + "</td>"), 1)
        self.assertLess(body.index("<td>1</td>"), body.index("<h3>Strong fits"))
        self.assertLess(body.index("<td>2</td>"), body.index("<h3>Other openings"))
        self.assertNotIn("Backend/full-stack:", body)

    def test_alternatives_do_not_hide_an_independent_required_skill(self):
        for requirement, fit, gap in (
            ("Python or SQL with Kafka required.", "aligned", "Kafka"),
            ("Kafka required with Python or SQL.", "aligned", "Kafka"),
            ("Azure Data Factory or AWS required.", "strong", None),
            ("Azure or experience with AWS required.", "strong", None),
        ):
            with self.subTest(requirement=requirement):
                role = self.candidate(required_qualifications="3 years of data engineering experience. " + requirement)
                self.assertTrue(evaluate(role))
                self.assertEqual(role.fit, fit)
                reasons = [r for r in role.fit_reasons if r.startswith("Required but not evidenced by profile:")]
                self.assertEqual(reasons, ["Required but not evidenced by profile: " + gap] if gap else [])
