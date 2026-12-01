import unittest
from job_tracker.models import Job
from job_tracker.profile import score, classify
from job_tracker.digest import render


class FitTests(unittest.TestCase):
    def candidate(self, **kw):
        data = dict(company="Example", job_id="1", title="Software Engineer",
                    url="https://example.com/1", location="India",
                    description="C# .NET TypeScript REST APIs SQL Azure microservices CI/CD",
                    verified=True, tier="confirmed", minimum_experience=3)
        data.update(kw)
        candidate = Job(**data)
        score(candidate)
        classify(candidate)
        return candidate

    def test_strong_requires_core_stack_services_score_and_experience(self):
        self.assertEqual(self.candidate().fit, "strong")
        for kwargs in ({"minimum_experience":4}, {"minimum_experience":None},
                       {"verified":False}, {"tier":"needs_review"},
                       {"description":"Java Python REST APIs SQL microservices Kubernetes CI/CD"}):
            self.assertEqual(self.candidate(**kwargs).fit, "aligned")

    def test_email_has_only_requested_groups_and_each_id_once(self):
        body = render([self.candidate(), self.candidate(job_id="2", minimum_experience=4)])["body"]["content"]
        import re
        self.assertEqual(re.findall(r"<h[23]>(.*?)</h[23]>", body),
                         ["New openings for today", "Strong fits", "Other openings aligning"])
        self.assertEqual(body.count("<td>1</td>"), 1)
        self.assertNotIn("Backend/full-stack:", body)
