import json
import sqlite3
import tempfile
import unittest
from dataclasses import replace
from http.client import BadStatusLine, IncompleteRead
from pathlib import Path
from unittest.mock import MagicMock, patch
from urllib.error import HTTPError

from job_tracker.__main__ import connector_payload, export_pending, main
from job_tracker.companies import COMPANIES, COMPANY_ALIASES
from job_tracker.digest import render
from job_tracker.eligibility import evaluate
from job_tracker.models import Company, Coverage, Job, canonical, text
from job_tracker.sources import (
    Http, SourceError, amazon, apple, ashby, atlassian, collect, eightfold, lever, smartrecruiters,
    structured_job, verify, workday, microsoft_queries, google, oracle, sharechat, talentbrew,
)
from job_tracker.store import StateError, Store, run_lock


def job(**kwargs):
    defaults = dict(company="Example", job_id="123", title="Data Engineer II",
                    url="https://example.com/jobs/123", location="Bengaluru, India",
                    description="Full-time. 3-5 years of data engineering experience. "
                                "Design production data pipelines. Write unit tests and deploy to production.",
                    employment="Full-time", verified=True, tier="confirmed")
    defaults.update(kwargs)
    return Job(**defaults)


def coverage(jobs, status="complete"):
    return Coverage("Example", status, "https://example.com/careers", len(jobs),
                    sum(j.verified and not j.rejection for j in jobs), [], jobs)


class RegistryTests(unittest.TestCase):
    def test_entire_requested_roster_and_all_previous_sources_remain_reachable(self):
        roster = json.loads(Path(__file__).with_name("employer_roster.json").read_text(encoding="utf-8"))
        registered = {c.name: c for c in COMPANIES}
        self.assertEqual(len(registered), len(COMPANIES))
        self.assertFalse(set(roster["previous"]) - registered.keys())
        for requested in roster["requested"]:
            with self.subTest(company=requested):
                targets = COMPANY_ALIASES.get(requested, (requested,))
                self.assertTrue(targets)
                self.assertFalse(set(targets) - registered.keys())
        for names in COMPANY_ALIASES.values():
            self.assertEqual(len(names), len(set(names)))
        additional = roster["additional"]
        self.assertEqual(len(additional), len(set(additional)))
        self.assertFalse(set(additional) - registered.keys())
        self.assertFalse(set(additional) & set(roster["requested"] + roster["previous"]))
        for name in additional:
            with self.subTest(additional=name):
                source = registered[name]
                self.assertIn(source.kind, ("greenhouse", "lever", "smartrecruiters"))
                self.assertTrue(source.board)
                self.assertEqual(
                    sum(1 for c in COMPANIES if c.kind == source.kind and c.board
                        and c.board.casefold() == source.board.casefold()), 1)
        self.assertNotEqual(COMPANY_ALIASES["Deloitte"][0], COMPANY_ALIASES["Deloitte"][1])
        self.assertNotEqual(registered["Booking.com"].career_url,
                            registered["Booking Holdings"].career_url)
        self.assertNotEqual(registered["IBM"].kind, registered["Confluent"].kind)


class EligibilityTests(unittest.TestCase):
    def test_new_bank_roster_keeps_explicit_rank_equivalence_requirement(self):
        for name in ("Barclays", "HSBC", "Citi", "Wells Fargo", "BNP Paribas",
                     "Standard Chartered", "Fidelity Investments", "BlackRock"):
            with self.subTest(company=name):
                uncertain = job(company=name, title="Associate Data Engineer")
                self.assertFalse(evaluate(uncertain))
                self.assertEqual(uncertain.tier, "needs_review")
                self.assertTrue(evaluate(job(company=name, title="Data Engineer II")))

    def test_explicit_level_and_other_india_location(self):
        self.assertTrue(evaluate(job(location="Lucknow, India")))
        self.assertTrue(evaluate(job(title="SDE2", location="India Remote")))

    def test_excluded_roles(self):
        for title in ("Data Engineer I", "SDE1",
                      "Graduate Data Engineer II", "Staff Backend Engineer", "Engineering Manager",
                      "Principal Data Engineer", "Data Engineer Intern", "Lead Data Engineer",
                      "Data Engineer II - Internships", "Data Engineer II - Graduates"):
            with self.subTest(title=title):
                self.assertFalse(evaluate(job(title=title)))

    def test_country_and_remote_not_inferred_from_description(self):
        self.assertFalse(evaluate(job(location="Remote", description="Full-time in India. 3 years experience")))
        self.assertFalse(evaluate(job(location="Bengaluru", country="US")))
        self.assertFalse(evaluate(job(location="Singapore")))
        self.assertFalse(evaluate(job(location="Hyderabad, Pakistan")))
        self.assertTrue(evaluate(job(location="Remote", country="IN")))

    def test_non_sde2_software_titles_with_required_minimum(self):
        self.assertTrue(evaluate(job(title="Data Engineer")))
        self.assertTrue(evaluate(job(title="Data Engineer", description="Full-time. 3-6 years experience.")))
        mid = job(title="ETL Engineer", description="Full-time, mid-level role. "
                  "3 to 6 years of experience. Own production data pipelines, unit tests and production.")
        self.assertTrue(evaluate(mid))
        self.assertIn("3 to 6 years of experience", mid.experience)

    def test_senior_experience_and_review_tier(self):
        for required in ("2+ years of experience", "3-5 years experience", "4 years of data engineering experience",
                         "Three or more years of relevant experience"):
            candidate = job(title="Senior Data Engineer", required_qualifications=required)
            self.assertTrue(evaluate(candidate))
            self.assertEqual(candidate.tier, "confirmed")
        self.assertFalse(evaluate(job(title="Senior Data Engineer",
                                      required_qualifications="5+ years experience")))
        candidate = job(title="Senior Data Engineer", description="Build APIs and services.")
        self.assertFalse(evaluate(candidate))
        self.assertEqual(candidate.tier, "needs_review")
        self.assertIsNone(candidate.minimum_experience)

    def test_mandatory_experience_not_preferred_or_lower_specialty(self):
        candidate = job(title="Senior Data Engineer", description=
                        "Build data pipelines. Required Qualifications: 3+ years of experience. Preferred Qualifications: "
                        "8 years of experience.")
        self.assertTrue(evaluate(candidate))
        self.assertEqual(candidate.minimum_experience, 3)
        self.assertFalse(evaluate(job(title="Senior Data Engineer", description=
                                     "Required Qualifications: 8 years of experience. "
                                     "3 years of backend data engineering experience.")))
        for requirement in ("Minimum 5 years", "3 years data engineering experience; "
                            "5 years of design or architecture experience",
                            "5+ years of Java development experience"):
            self.assertFalse(evaluate(job(required_qualifications=requirement)))
        self.assertFalse(evaluate(job(required_qualifications="Five years of data engineering experience")))

    def test_role_nature_specialties_levels_and_stack_mismatch(self):
        self.assertTrue(evaluate(job(title="Member of Technical Staff")))
        self.assertTrue(evaluate(job(title="Data Engineer", description="3 years experience in Elixir.")))
        for title in ("Software Account Executive", "Data Engineer III", "Embedded Data Engineer",
                      "Senior Data Scientist", "Software Test Engineer", "Principal Member of Technical Staff",
                      "MTS III Data Engineer", "Software Development Engineer in Test"):
            self.assertFalse(evaluate(job(title=title)), title)
        candidate = job(description="3 years experience. Partner with hardware engineers. Build data pipelines.")
        self.assertTrue(evaluate(candidate))
        for description in (
            "3 years experience. We are looking for an embedded software engineer to develop AI kernels.",
            "3 years experience. We are seeking passionate and skilled Embedded Linux Software Developers.",
            "3 years experience. Design and development of low level firmware for CPU bootstrapping.",
            "3 years experience. Performs critical pre- and post-silicon verification.",
            "3 years experience. Preferred Qualifications: C++. "
            "Principal Duties and Responsibilities: Performs critical post-silicon verification.",
        ):
            self.assertFalse(evaluate(job(description=description)), description)
        self.assertTrue(evaluate(job(description=
            "3 years experience. Build production data pipelines. Preferred Qualifications: "
            "Experience with embedded software development.")))
        self.assertTrue(evaluate(job(description=
            "3 years experience. Experience with embedded software development or other C++ development.")))
        self.assertTrue(evaluate(job(description=
            "3 years experience. Develop firmware tools and backend infrastructure for partner teams.")))

    def test_fulltime_and_application_unknown_are_excluded(self):
        self.assertFalse(evaluate(job(employment=None, description="3 years of experience")))
        self.assertFalse(evaluate(job(employment="Contract", description="Full-time. 3 years experience")))
        self.assertFalse(evaluate(job(verified=False)))
        self.assertFalse(evaluate(job(description="Full-time. 8 years of data engineering experience")))
        self.assertFalse(evaluate(job(description="Full-time. 0-2 years of experience")))
        self.assertFalse(evaluate(job(employment=None, description=
                                     "Benefits are available for full-time employees. Design APIs.")))

    def test_unknowns_are_preserved(self):
        candidate = job(description="Full-time. Design APIs.", posted=None, updated=None, arrangement=None)
        self.assertTrue(evaluate(candidate))
        self.assertIsNone(candidate.experience)
        self.assertIsNone(candidate.posted)
        self.assertIsNone(candidate.arrangement)


class FakeHttp:
    def __init__(self, company, responses=None, page=None):
        self.company = company
        self.responses = responses or []
        self.page = page if page is not None else ""
        self.calls = []

    def allowed(self, url):
        Http(self.company).allowed(url)

    def json(self, url, payload=None):
        self.calls.append((url, payload))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def get(self, url, payload=None):
        self.calls.append((url, payload))
        if isinstance(self.page, Exception):
            raise self.page
        return url, self.page


class PagesHttp(FakeHttp):
    def get(self, url, payload=None):
        self.calls.append((url, payload))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return url, response


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.company = Company("Example", "https://example.com/careers", "greenhouse", "example")

    def test_failures_are_not_empty_success(self):
        result = collect(self.company, http=FakeHttp(self.company, [SourceError("HTTP 403")]))
        self.assertEqual(result.status, "failed")
        self.assertIn("HTTP 403", result.errors[0])

    def test_workday_redacted_record_does_not_discard_public_candidates(self):
        company = replace(self.company, kind="workday", career_url="https://example.com/External")
        row = {"title": "Data Engineer II", "externalPath": "/job/India/123"}
        detail = {"jobReqId": "123", "title": row["title"],
                  "externalUrl": "https://example.com/job/India/123",
                  "jobDescription": job().description, "location": "India",
                  "timeType": "Full-time", "canApply": True, "posted": True}
        http = FakeHttp(company, [
            {"total": 2, "jobPostings": [row, {"bulletFields": ["R-456"]}]},
            {"jobPostingInfo": detail}, {"jobPostingInfo": detail}],
            "<h1>Data Engineer II</h1>")
        result = collect(company, http=http)
        self.assertEqual(result.seen, 2)
        self.assertEqual(result.eligible, 1)
        self.assertEqual(result.status, "incomplete")
        self.assertEqual(result.failure_kind, "source_record_unavailable")
        self.assertIn("R-456", result.errors[0])

    def test_greenhouse_count_mismatch(self):
        result = collect(self.company, http=FakeHttp(self.company, [{"jobs": [], "meta": {"total": 3}}]))
        self.assertEqual(result.status, "failed")

    def test_greenhouse_empty_complete_and_unknown_metadata(self):
        result = collect(self.company, http=FakeHttp(self.company, [{"jobs": [], "meta": {"total": 0}}]))
        self.assertEqual(result.status, "complete")
        row = {"id": 123, "company_name": "Example", "title": "Data Engineer II",
               "absolute_url": "https://example.com/jobs/123", "location": {"name": "India"},
               "content": "Design APIs", "metadata": []}
        result = collect(self.company, http=FakeHttp(self.company, [{"jobs": [row]}]))
        self.assertEqual(result.eligible, 0)
        self.assertIsNone(result.jobs[0].posted)
        self.assertEqual(result.jobs[0].rejection, "Full-time employment unavailable")

    def test_amazon_nulls_country_filter_and_pagination(self):
        company = Company("Amazon", "https://www.amazon.jobs/", "amazon")
        row = {"id_icims": "123", "title": "Software Development Engineer II",
               "job_path": "/en/jobs/123", "location": "IN, KA, Bengaluru", "country_code": "IND",
               "description": None, "basic_qualifications": "3+ years of non-internship professional "
               "data engineering experience", "preferred_qualifications": None,
               "job_schedule_type": "Full-Time"}
        http = FakeHttp(company, [{"hits": 2, "jobs": [row]},
                                 {"hits": 2, "jobs": [dict(row, id_icims="124", job_path="/en/jobs/124")]}])
        jobs, _ = amazon(company, http)
        self.assertEqual(len(jobs), 2)
        self.assertIn("country=IND", http.calls[0][0])
        self.assertIn("offset=1", http.calls[1][0])
        self.assertIn("3+ years", jobs[0].description)

    def test_dedup_same_id_and_canonical_url(self):
        row = {"id": 123, "company_name": "Example", "title": "Data Engineer II",
               "absolute_url": "https://example.com/jobs/123", "location": {"name": "India"},
               "content": "Design APIs", "metadata": []}
        result = collect(self.company, http=FakeHttp(self.company, [{"jobs": [
            row, dict(row, absolute_url="https://example.com/jobs/123?utm_source=duplicate")]}]))
        self.assertEqual(result.seen, 1)

    def test_application_requires_job_identity_title_and_apply(self):
        http = FakeHttp(self.company, page="<h1>Data Engineer II</h1><form>Apply now 123</form>")
        self.assertTrue(verify(job(), http))
        for page in ("<h1>All careers</h1>Data Engineer II 123 Apply now",
                     "<h1>Data Engineer II</h1>123",
                     "<h1>Data Engineer II</h1><form>123 Position is closed</form>",
                     "<h1>Data Engineer II</h1><form>124 Apply now</form>",
                     "<h1>Data Engineer II</h1><form>1234 Apply now</form>"):
            with self.subTest(page=page):
                self.assertFalse(verify(job(), FakeHttp(self.company, page=page)))

    def test_failed_application_marks_coverage_incomplete(self):
        row = {"id": 123, "company_name": "Example", "title": "Data Engineer II",
               "absolute_url": "https://example.com/jobs/123", "location": {"name": "India"},
               "content": "Full-time. 3 years of experience.", "metadata": []}
        result = collect(self.company, http=FakeHttp(
            self.company, [{"jobs": [row]}], SourceError("HTTP 503")))
        self.assertEqual(result.status, "incomplete")
        self.assertFalse(result.jobs[0].verified)
        self.assertFalse(any("Live official application page verified" == s for s in result.jobs[0].evidence))

    def test_employer_identity_and_off_domain_rejected(self):
        result = collect(self.company, http=FakeHttp(self.company, [{"jobs": [
            {"company_name": "Other Employer"}]}]))
        self.assertEqual(result.status, "failed")
        for url in ("http://example.com/jobs/123", "https://evil.example.net/jobs/123",
                    "https://127.0.0.1/jobs", "https://example.com:8000/jobs"):
            with self.subTest(url=url):
                with self.assertRaises((SourceError, ValueError)):
                    Http(self.company).allowed(url)

    def test_lever_pagination_and_repetition(self):
        def row(i):
            return {"id": str(i), "text": "Data Engineer II",
                    "hostedUrl": "https://jobs.lever.co/example/" + str(i), "categories": {}}
        http = FakeHttp(self.company, [[row(i) for i in range(100)], [row(100)]])
        jobs, _ = lever(self.company, http, "example")
        self.assertEqual(len(jobs), 101)
        self.assertIn("skip=100", http.calls[1][0])
        http = FakeHttp(self.company, [[row(i) for i in range(100)], [row(1)]])
        with self.assertRaisesRegex(SourceError, "repeated"):
            lever(self.company, http, "example")

    def test_workday_complete_pagination_and_early_end(self):
        company = Company("Example", "https://example.wd5.myworkdayjobs.com/External")
        rows = [{"externalPath": "/job/123", "title": "Data Engineer II"}]
        detail = {"jobPostingInfo": {"jobReqId": "123", "title": "Data Engineer II",
                  "location": "India", "timeType": "Full time", "jobDescription": "3 years experience",
                  "externalUrl": "https://example.wd5.myworkdayjobs.com/External/job/123"}}
        http = FakeHttp(company, [{"total": 1, "jobPostings": rows}, detail])
        jobs, _ = workday(company, http, company.career_url)
        self.assertEqual(len(jobs), 1)
        self.assertEqual(http.calls[0][1]["offset"], 0)
        with self.assertRaisesRegex(SourceError, "ended early"):
            workday(company, FakeHttp(company, [{"total": 2, "jobPostings": []}]), company.career_url)

    def test_workday_zero_total_sentinel_and_india_facet(self):
        company = Company("Example", "https://example.wd5.myworkdayjobs.com/External", "workday")
        rows = [{"externalPath": "/job/" + str(i), "title": "Accountant"} for i in range(21)]
        initial = {"total": 2000, "jobPostings": [], "facets": [{
            "facetParameter": "locationCountry",
            "values": [{"id": "india-country-id", "descriptor": "India"}]}]}
        http = FakeHttp(company, [initial, {"total": 21, "jobPostings": rows[:20]},
                                  {"total": 0, "jobPostings": rows[20:]}])
        jobs, _ = workday(company, http, company.career_url)
        self.assertEqual(jobs, [])
        self.assertEqual(http.enumerated, 21)
        self.assertEqual(http.calls[1][1]["appliedFacets"], {"locationCountry": ["india-country-id"]})
        self.assertEqual(http.calls[2][1]["offset"], 20)

    def test_workday_shared_host_uses_exact_tenant_and_site_not_hostname(self):
        for tenant, site in (("wf", "wellsfargojobs"), ("fmr", "FidelityCareers")):
            owner = Company("Example", "https://wd1.myworkdaysite.com/recruiting/" +
                            tenant + "/" + site, "workday")
            http = FakeHttp(owner, [{"total": 0, "jobPostings": []}])
            self.assertEqual(workday(owner, http, owner.career_url)[0], [])
            expected = "https://wd1.myworkdaysite.com/wday/cxs/" + tenant + "/" + site
            self.assertEqual(http.calls[0][0], expected + "/jobs")
            live = Http(owner)
            live.allowed(expected + "/job/India/123")
            live.allowed(owner.career_url + "/job/India/123")
            with self.assertRaisesRegex(SourceError, "Off-tenant"):
                live.allowed("https://wd1.myworkdaysite.com/wday/cxs/other/" + site + "/jobs")
            with self.assertRaisesRegex(SourceError, "Off-tenant"):
                live.allowed("https://wd1.myworkdaysite.com/recruiting/" + tenant + "/OtherSite")
            with self.assertRaises(SourceError):
                live.allowed("https://wd2.myworkdaysite.com/recruiting/" + tenant + "/" + site)

    def test_wells_fargo_accepts_its_published_case_correct_path_but_not_other_sites(self):
        owner = next(c for c in COMPANIES if c.name == "Wells Fargo")
        http = Http(owner)
        http.allowed("https://wd1.myworkdaysite.com/recruiting/wf/WellsFargoJobs/job/India/R-123")
        http.allowed("https://wd1.myworkdaysite.com/wday/cxs/wf/WellsFargoJobs/job/India/R-123")
        with self.assertRaises(SourceError):
            http.allowed("https://wd1.myworkdaysite.com/recruiting/wf/WellsFargoJobsOther/job/R-123")

    def test_multiple_workday_boards_are_all_enumerated_without_summing_overlaps(self):
        owner = Company("Nike", "https://nike.wd1.myworkdayjobs.com/nke", "workday",
                        additional_urls=("https://nike.wd1.myworkdayjobs.com/nke2",))
        def page(*ids):
            return {"total": len(ids), "jobPostings": [
                {"externalPath": "/job/" + str(i), "title": "Accountant"} for i in ids]}
        http = FakeHttp(owner, [page(1, 2), page(2, 3)])
        result = collect(owner, http=http)
        self.assertEqual((result.status, result.seen), ("complete", 3))
        self.assertEqual(result.scope, "multiple_verified_inventories")
        self.assertIn("/nke/jobs", http.calls[0][0])
        self.assertIn("/nke2/jobs", http.calls[1][0])
        failed = collect(owner, http=FakeHttp(owner, [page(1), {
            "total": 1, "jobPostings": []}]))
        self.assertEqual((failed.status, failed.seen), ("incomplete", 1))
        self.assertIn("ended early", failed.errors[0])

    def test_new_multilabel_employer_domains_do_not_trust_other_companies(self):
        for suffix in ("co.in", "bank.in"):
            http = Http(Company("Example", "https://careers.example." + suffix + "/"))
            http.allowed("https://jobs.example." + suffix + "/123")
            with self.assertRaises(SourceError):
                http.allowed("https://careers.other." + suffix + "/123")

    def test_workday_capped_search_cannot_claim_complete(self):
        company = Company("Example", "https://example.wd5.myworkdayjobs.com/External", "workday")
        with self.assertRaisesRegex(SourceError, "capped"):
            workday(company, FakeHttp(company, [{"total": 2000, "jobPostings": []}]), company.career_url)

    def test_listing_overshoot_cannot_claim_complete(self):
        company = Company("Example", "https://example.wd5.myworkdayjobs.com/External", "workday")
        with self.assertRaisesRegex(SourceError, "count mismatch"):
            workday(company, FakeHttp(company, [{"total": 1, "jobPostings": [
                {"externalPath": "/job/1", "title": "Accountant"},
                {"externalPath": "/job/2", "title": "Accountant"}]}]), company.career_url)
        company = replace(self.company, kind="eightfold", board="example.com")
        with self.assertRaisesRegex(SourceError, "count mismatch"):
            eightfold(company, FakeHttp(company, [{"data": {"count": 1, "sortBy": "timestamp",
                "positions": [{"id": 1, "name": "Accountant"}, {"id": 2, "name": "Accountant"}]}}],
                '<script>window._EF_GROUP_ID = "example.com";</script>'))

    def test_current_public_application_metadata_is_checked(self):
        candidate = job(source_kind="workday", verification_url="https://example.com/api/job/123")
        info = {"jobReqId": "123", "title": candidate.title, "canApply": True, "posted": True,
                "jobDescription": candidate.description, "timeType": "Full-time", "location": "India",
                "country": {"descriptor": "India"}}
        http = FakeHttp(self.company, [{"jobPostingInfo": info}], "<h1>Data Engineer II</h1>")
        self.assertTrue(verify(candidate, http))
        for change in ({"canApply": False}, {"posted": False},
                       {"jobDescription": "Full-time. 10 years of data engineering experience."},
                       {"jobReqId": "124"}, {"timeType": "Part-time"}):
            with self.subTest(change=change):
                self.assertFalse(verify(job(source_kind="workday",
                                           verification_url="https://example.com/api/job/123"),
                                        FakeHttp(self.company, [{"jobPostingInfo": dict(info, **change)}],
                                                 "<h1>Data Engineer II</h1>")))

    def test_eightfold_identity_dates_pagination_and_no_seniority_inference(self):
        company = replace(self.company, kind="eightfold", board="example.com")
        row = {"id": 555, "displayJobId": "123", "name": "Data Engineer II"}
        detail = dict(row, publicUrl="https://example.com/careers/job/555",
                      jobDescription=job().description, locations=["India"], postedTs=1793443200,
                      efcustomTextEmploymentType=["Full-Time"], workLocationOption="hybrid")
        http = FakeHttp(company, [{"data": {"count": 2, "sortBy": "timestamp", "positions": [row]}}, {"data": detail},
                                  {"data": {"count": 2, "sortBy": "timestamp", "positions": [
                                      {"id": 556, "name": "Senior Data Engineer"}]}},
                                  {"data": dict(detail, id=556, displayJobId="124",
                                                name="Senior Data Engineer")}],
                        '<script>window._EF_GROUP_ID = "example.com";</script>')
        jobs, _ = eightfold(company, http)
        self.assertEqual(len(jobs), 2)
        self.assertEqual(jobs[0].job_id, "123")
        self.assertEqual(jobs[0].employment, "Full-Time")
        self.assertIsNotNone(jobs[0].posted)
        self.assertIn("start=1", http.calls[-2][0])
        self.assertIn("sort_by=timestamp", http.calls[-2][0])
        self.assertEqual(http.enumerated, 2)
        with self.assertRaisesRegex(SourceError, "sort was not honored"):
            eightfold(company, FakeHttp(company, [
                {"data": {"count": 0, "positions": [], "sortBy": "distance"}}],
                '<script>window._EF_GROUP_ID = "example.com";</script>'))

    def test_shared_eightfold_tenant_scope_is_not_widened(self):
        company = Company("PayPal", "https://paypal.eightfold.ai/careers", "eightfold", "paypal.com")
        with self.assertRaises(SourceError):
            Http(company).allowed("https://another.eightfold.ai/careers")

    def test_eightfold_overlap_deduplicates_but_still_requires_total_and_progress(self):
        company = replace(self.company, kind="eightfold", board="example.com")
        config = '<script>window._EF_GROUP_ID = "example.com";</script>'
        rows = [{"id": i, "name": "Accountant"} for i in range(3)]
        def page(values):
            return {"data": {"count": 3, "sortBy": "timestamp", "positions": values}}
        http = FakeHttp(company, [page(rows[:2]), page(rows[1:])], config)
        eightfold(company, http)
        self.assertEqual(http.seen_count, 3)
        self.assertIn("start=2", http.calls[-1][0])
        with self.assertRaisesRegex(SourceError, "repeated page"):
            eightfold(company, FakeHttp(company, [page(rows[:2]), page(rows[:2])], config))
        with self.assertRaisesRegex(SourceError, "count mismatch"):
            eightfold(company, FakeHttp(company, [page(rows[:1]), page(rows[:2])], config))

    def test_microsoft_keyword_union_stops_on_rate_limit(self):
        company = replace(self.company, name="Microsoft", kind="eightfold", board="example.com")
        row = {"id": 555, "displayJobId": "123", "name": "Data Engineer II"}
        detail = dict(row, publicUrl="https://example.com/careers/job/555",
                      jobDescription=job().description, locations=["India"],
                      efcustomTextEmploymentType=["Full-Time"])
        page = '<script>window._EF_GROUP_ID = "example.com";</script>'
        search = {"data": {"count": 1, "sortBy": "timestamp", "positions": [row]}}
        with patch("job_tracker.sources.SEARCH_TERMS", ("Data Engineer", "Data Platform")):
            http = FakeHttp(company, [search, {"data": detail}, search], page)
            jobs, _ = microsoft_queries(company, http)
            self.assertEqual(len(jobs), 1)
            self.assertEqual(http.enumerated, 1)
            self.assertIn("query=Data+Engineer", http.calls[1][0])
            self.assertEqual(sum(url == company.career_url for url, _ in http.calls), 1)
            self.assertEqual(sum("/search?" in url for url, _ in http.calls), 2)
            limited = collect(company, http=FakeHttp(
                company, [SourceError("HTTP 429", "source_rate_limited")], page))
            self.assertEqual(limited.scope, "targeted_keyword_queries")
            self.assertEqual(limited.failure_kind, "source_rate_limited")

    def test_employment_enrichment_and_verified_review_candidate(self):
        row = {"id": 123, "title": "Senior Data Engineer", "company_name": "Example",
               "absolute_url": "https://example.com/jobs/123", "location": {"name": "India"},
               "content": "Build APIs", "metadata": []}
        posting = {"@type": "JobPosting", "title": row["title"], "employmentType": "FULL_TIME",
                   "jobLocation": {"address": {"addressCountry": "India"}},
                   "description": "Build APIs"}
        page = '<script type="application/ld+json">' + json.dumps(posting) + '</script><form></form>'
        http = FakeHttp(self.company, [{"jobs": [row]}], page)
        result = collect(self.company, http=http)
        self.assertEqual(result.needs_review, 1)
        self.assertEqual(result.eligible, 0)
        self.assertTrue(result.jobs[0].verified)
        self.assertEqual(len(http.calls), 2)

    def test_verified_eightfold_partial_results_survive_pagination_rate_limit(self):
        company = replace(self.company, kind="eightfold", board="example.com")
        row = {"id": 555, "displayJobId": "123", "name": "Data Engineer II"}
        detail = dict(row, publicUrl="https://example.com/careers/job/555",
                      jobDescription=job().description, locations=["India"],
                      efcustomTextEmploymentType=["Full-Time"],
                      positionUserActions={"applyAction": {"status": "allowed"}})
        http = FakeHttp(company, [
            {"data": {"count": 2, "sortBy": "timestamp", "positions": [row]}},
            {"data": detail}, SourceError("HTTP 429", "source_rate_limited")],
            '<script>window._EF_GROUP_ID = "example.com";</script>')
        result = collect(company, http=http)
        self.assertEqual(result.status, "incomplete")
        self.assertEqual(result.eligible, 1)
        self.assertTrue(result.jobs[0].verified)
        self.assertEqual(sum("/position_details" in url for url, _ in http.calls), 1)

    def test_eightfold_virtual_id_joins_metadata_without_inventing_ats_id(self):
        candidate = job(job_id="ATS-123", url="https://example.com/careers/job/555",
                        source_kind="eightfold",
                        verification_url="https://example.com/api/position_details?position_id=555")
        value = {"@type": "JobPosting", "title": candidate.title, "employmentType": "FULL_TIME",
                 "jobLocation": {"address": {"addressCountry": "India"}}}
        detail = structured_job(self.company, value, candidate.url, candidate)
        self.assertEqual(detail.job_id, "ATS-123")
        with self.assertRaises(SourceError):
            structured_job(self.company, value, candidate.url)

    def test_hidden_portal_configuration_is_not_a_job_closure(self):
        candidate = job(source_kind="eightfold", verification_url="https://example.com/api/job/123")
        detail = {"displayJobId": "123", "name": candidate.title,
                  "jobDescription": candidate.description, "locations": ["India"],
                  "efcustomTextEmploymentType": ["Full-Time"],
                  "positionUserActions": {"applyAction": {"status": "log_in"}}}
        page = '<code style="display: none;">{"error":"This job is closed"}</code>' \
               '<p>Data Engineer II</p>'
        self.assertTrue(verify(candidate, FakeHttp(self.company, page=page),
                               fresh_metadata={"data": detail}))
        self.assertFalse(verify(candidate, FakeHttp(self.company, page="<p>This job is closed</p>"),
                                fresh_metadata={"data": detail}))
        self.assertEqual(text("<div hidden>ignored</div><p>3<br aria-hidden=true> years experience</p>"),
                         "3 years experience")

    def test_ashby_preserves_actual_secondary_india_country(self):
        row = {"id": "123", "title": "Data Engineer II",
               "jobUrl": "https://jobs.ashbyhq.com/example/123", "employmentType": "FullTime",
               "descriptionHtml": "3 years of data engineering experience", "location": "US-Remote",
               "address": {"postalAddress": {"addressCountry": "United States"}},
               "secondaryLocations": [{"location": "IN-Remote", "address": {
                   "postalAddress": {"addressCountry": "India"}}}]}
        jobs, _ = ashby(self.company, FakeHttp(self.company, [{"jobs": [row]}]), "example")
        self.assertIsNone(jobs[0].country)
        self.assertIn("India", jobs[0].location)
        self.assertTrue(evaluate(jobs[0], require_verified=False))

    def test_ashby_nullable_addresses_preserve_locations_without_inventing_a_country(self):
        for primary in (None, {"postalAddress": None},
                        {"postalAddress": {"addressCountry": "United States"}}):
            with self.subTest(primary=primary):
                row = {"id": "123", "title": "Data Engineer II",
                       "jobUrl": "https://jobs.ashbyhq.com/example/123",
                       "employmentType": "FullTime", "descriptionHtml": "3 years of data engineering experience",
                       "location": "US-Remote", "address": primary,
                       "secondaryLocations": [{"location": "Bengaluru, India", "address": None}]}
                jobs, _ = ashby(self.company, FakeHttp(self.company, [{"jobs": [row]}]), "example")
                self.assertEqual(len(jobs), 1)
                self.assertIsNone(jobs[0].country)
                self.assertTrue(evaluate(jobs[0], require_verified=False))
                row["secondaryLocations"][0]["location"] = "Location unavailable"
                jobs, _ = ashby(self.company, FakeHttp(self.company, [{"jobs": [row]}]), "example")
                self.assertFalse(evaluate(jobs[0], require_verified=False))

    def test_parser_failure_is_distinct_from_portal_failure(self):
        unavailable = collect(self.company, http=FakeHttp(
            self.company, [SourceError("HTTP 404", "portal_unavailable")]))
        malformed = collect(self.company, http=FakeHttp(self.company, [[]]))
        self.assertEqual(unavailable.failure_kind, "portal_unavailable")
        self.assertEqual(malformed.failure_kind, "parser_or_query_error")
        self.assertEqual(malformed.status, "failed")

    def test_rate_limit_preserves_partial_enumeration_without_alerting(self):
        company = replace(self.company, kind="eightfold", board="example.com")
        http = FakeHttp(company, [
            {"data": {"count": 2, "sortBy": "timestamp",
                      "positions": [{"id": 1, "name": "Senior Data Engineer"}]}},
            SourceError("HTTP 429", "source_rate_limited")],
            '<script>window._EF_GROUP_ID = "example.com";</script>')
        result = collect(company, http=http)
        self.assertEqual((result.status, result.seen, result.eligible), ("incomplete", 1, 0))
        self.assertEqual(result.failure_kind, "source_rate_limited")

    def test_long_retry_after_does_not_retry_early(self):
        http = Http(self.company, retries=1)
        error = HTTPError(self.company.career_url, 429, "rate limited", {"Retry-After": "120"}, None)
        with patch.object(http.opener, "open", side_effect=error) as request, \
                patch("job_tracker.sources.time.sleep"):
            with self.assertRaisesRegex(SourceError, "longer Retry-After") as failure:
                http.get(self.company.career_url)
        self.assertEqual(request.call_count, 1)
        self.assertEqual(failure.exception.kind, "source_rate_limited")

    def test_truncated_response_retries_without_using_partial_body(self):
        http = Http(self.company, retries=1)
        response = MagicMock()
        response.__enter__.return_value = response
        response.url = self.company.career_url
        response.read.side_effect = [IncompleteRead(b"partial", 20), b'{"jobs": []}']
        with patch.object(http.opener, "open", return_value=response), \
                patch("job_tracker.sources.time.sleep"):
            self.assertEqual(http.json(self.company.career_url), {"jobs": []})
        self.assertEqual(http.request_count, 2)

    def test_exhausted_http_protocol_errors_are_failed_coverage(self):
        for error in (IncompleteRead(b"partial", 20), BadStatusLine("invalid status")):
            with self.subTest(error=type(error).__name__):
                http = Http(self.company, retries=2)
                response = MagicMock()
                response.__enter__.return_value = response
                response.url = self.company.career_url
                response.read.side_effect = error
                with patch.object(http.opener, "open", return_value=response), \
                        patch("job_tracker.sources.time.sleep"):
                    result = collect(self.company, http=http)
                self.assertEqual(http.request_count, 3)
                self.assertEqual((result.status, result.failure_kind, result.eligible),
                                 ("failed", "portal_unavailable", 0))
                self.assertTrue(result.errors)

    def test_workday_pacing_and_cooldown_are_shared_between_tenants(self):
        first = Http(Company("One", "https://one.wd5.myworkdayjobs.com/External", "workday"), retries=0)
        second = Http(Company("Two", "https://two.wd5.myworkdayjobs.com/External", "workday"), retries=0)
        with patch("job_tracker.sources.time.monotonic", return_value=100), \
                patch("job_tracker.sources.time.sleep") as sleep, \
                patch.object(Http, "workday_last_request", 99), \
                patch.object(Http, "workday_not_before", 110), \
                patch.object(first.opener, "open", side_effect=SourceError("fixture")), \
                patch.object(second.opener, "open", side_effect=SourceError("fixture")):
            for http in (first, second):
                with self.assertRaises(SourceError):
                    http.get(http.company.career_url)
            self.assertEqual([c.args[0] for c in sleep.call_args_list], [10, 10])

    def test_jsonld_direct_apply_requires_exact_identity_and_title(self):
        posting = {"@type": "JobPosting", "identifier": {"value":"123"},
                   "title": job().title, "directApply": True}
        page = '<script type="application/ld+json">' + json.dumps(posting) + '</script>'
        self.assertTrue(verify(job(), FakeHttp(self.company, page=page)))
        posting["directApply"] = False
        page = '<script type="application/ld+json">' + json.dumps(posting) + '</script>'
        self.assertFalse(verify(job(), FakeHttp(self.company, page=page)))

    def test_greenhouse_custom_widget_uses_live_official_form_and_preserves_identity(self):
        row = {"id":123,"title":job().title,"company_name":"Example",
               "absolute_url":"https://example.com/obsolete/search?gh_jid=123",
               "location":{"name":"India"},"content":job().description,
               "metadata":[{"name":"Employment type","value":"Full-time"}]}
        widget = '<script src="https://boards.greenhouse.io/embed/job_board/js?for=example"></script>'
        form = '<title>Job Application for Data Engineer II at Example</title><form><input value="123"></form>'
        http = PagesHttp(self.company, [{"jobs":[row]}, widget, form])
        result = collect(self.company, http=http)
        self.assertEqual(result.eligible, 1)
        self.assertIn("job-boards.greenhouse.io/example/jobs/123", http.calls[1][0])
        self.assertIn("embed/job_app?for=example&token=123", result.jobs[0].url)
        self.assertTrue(result.jobs[0].verified)

    def test_smartrecruiters_fresh_active_contract_overrides_listing(self):
        candidate = job(source_kind="smartrecruiters", verification_url="https://api.smartrecruiters.com/example")
        detail = {"id":"123","name":candidate.title,"active":True,"visibility":"PUBLIC",
                  "location":{"fullLocation":"India","country":"in"},
                  "typeOfEmployment":{"label":"Full-time"},
                  "jobAd":{"sections":{"description":{"text":candidate.description}}}}
        self.assertTrue(verify(candidate, FakeHttp(self.company,[detail],"<html>Public job shell</html>")))
        detail["active"] = False
        self.assertFalse(verify(candidate, FakeHttp(self.company,[detail],"<html>Public job shell</html>")))

    def test_greenhouse_redirected_employer_schema_requires_exact_url_id_and_title(self):
        candidate = job(title="Data Engineer II & Platform", source_kind="greenhouse",
                        verification_url="https://job-boards.greenhouse.io/example/jobs/123")
        url = "https://example.com/careers/data-engineer-123/"
        posting = {"@type": "JobPosting", "title": candidate.title.replace("&", "&amp;"), "url": url,
                   "directApply": True, "employmentType": "FULL_TIME"}
        raw = '<script type="application/ld+json">' + json.dumps(posting) + '</script>'
        self.assertTrue(verify(candidate, FakeHttp(self.company), cached_page=(url, raw)))
        for change in ({"title": "Different Engineer"}, {"url": url.replace("123", "1234")}):
            value = dict(posting, **change)
            with self.subTest(change=change), self.assertRaisesRegex(SourceError, "no explicit ID"):
                structured_job(self.company, value, value["url"], candidate)

    def test_talentbrew_country_filter_total_and_pagination_are_checked(self):
        company = Company("Intuit", "https://jobs.intuit.com/search-jobs", "talentbrew")
        seed = ('<section id="search-results" data-ajax-post-url="/search-jobs/resultspost" '
                'data-search-type="5" data-search-results-module-name="Search Results"></section>'
                '<input data-display="India" data-facet-type="2" data-id="1269750" data-count="2">')
        def result(number, total=2):
            return {"results": '<section id="search-results" data-total-job-results="{}" '
                    'data-total-pages="2" data-current-page="{}" data-search-type="5" '
                    'data-search-results-module-name="Search Results"></section>'
                    '<a class="sr-item" data-job-id="{}" href="/job/{}" '
                    'data-ui_object_detail="Accountant">Accountant</a>'.format(total, number, number, number)}
        http = PagesHttp(company, [seed, result(1), result(2)])
        talentbrew(company, http)
        self.assertEqual(http.seen_count, 2)
        self.assertEqual(http.calls[1][1]["FacetFilters"][0]["ID"], "1269750")
        with self.assertRaisesRegex(SourceError, "total/page changed"):
            talentbrew(company, PagesHttp(company, [seed, result(1), result(2, 3)]))

    def test_talentbrew_checks_the_actual_id_bound_application(self):
        company = replace(self.company, trusted_hosts=("intuit.avature.net",))
        candidate = job(source_kind="talentbrew")
        posting = {"@type": "JobPosting", "identifier": "123", "title": candidate.title}
        raw = ('<script type="application/ld+json">' + json.dumps(posting) + '</script>'
               '<a href="https://intuit.avature.net/externalCareers/JobApplication?pipelineId=123">Apply Now</a>')
        self.assertTrue(verify(candidate, FakeHttp(company, page="<h1>Data Engineer II</h1>"),
                               cached_page=(candidate.url, raw)))
        self.assertFalse(verify(candidate, FakeHttp(company, page="<h1>Data Engineer II</h1>"),
                                cached_page=(candidate.url, raw.replace("pipelineId=123", "pipelineId=124"))))

    def test_google_total_checked_hydration_does_not_infer_employment_or_dates(self):
        company = next(c for c in COMPANIES if c.name == "Google")
        def page(identifier, number, trailing=True):
            row = [None] * (21 if trailing else 20)
            row[0:2] = [identifier, "Data Engineer II"]
            row[3] = [None, "Build software services"]
            row[4] = row[19] = [None, "3 years of data engineering experience"]
            row[9] = [["Bengaluru, India", [], "Bengaluru", "", "", "IN"]]
            row[10] = [None, "Develop production data pipelines"]
            row[12] = [1796000000]
            if trailing:
                row[20] = 2
            data = [[row], None, 2, 1]
            next_link = ('<a href="' + company.career_url + '&amp;page=2"></a>') if number == 1 else ""
            return ("<script>AF_initDataCallback({key:'ds:1',hash:'1',data:" + json.dumps(data) +
                    ",sideChannel:{}});</script><a href=\"/about/careers/applications/jobs/results/" +
                    identifier + "-data-engineer\"></a>" + next_link)
        result = collect(company, http=PagesHttp(company, [page("123", 1), page("124", 2, False)]))
        self.assertEqual((result.status, result.seen, result.eligible), ("incomplete", 2, 0))
        self.assertEqual(result.failure_kind, "source_metadata_unavailable")
        self.assertTrue(all(j.employment is None and j.posted is None for j in result.jobs))
        self.assertIn("no explicit full-time", result.errors[0])
        repeated = collect(company, http=PagesHttp(company, [page("123", 1), page("123", 2)]))
        self.assertEqual((repeated.status, repeated.seen, repeated.eligible), ("incomplete", 1, 0))
        self.assertIn("repeated ID", repeated.errors[0])

    def test_oracle_pagination_requires_exact_progress_and_unique_total(self):
        company = next(c for c in COMPANIES if c.name == "Oracle")
        initial = {"items": [{"locationsFacet": [{"Name": "India", "Id": 7, "TotalCount": 2}]}]}
        def page(offset, identifier):
            return {"items": [{"TotalJobsCount": 2, "SiteNumber": company.board, "SelectedLocationsFacet": "7",
                               "Offset": offset, "SortBy": "POSTING_DATES_DESC",
                               "requisitionList": [{"Id": identifier, "Title": "Accountant"}]}]}
        http = FakeHttp(company, [initial, page(0, "123"), page(1, "124")])
        oracle(company, http)
        self.assertEqual(http.seen_count, 2)
        with self.assertRaisesRegex(SourceError, "repeated requisition"):
            oracle(company, FakeHttp(company, [initial, page(0, "123"), page(1, "123")]))

    def test_oracle_counted_india_inventory_keeps_missing_schedule_explicit(self):
        company = next(c for c in COMPANIES if c.name == "Oracle")
        initial = {"items": [{"locationsFacet": [{"Name": "India", "Id": 7, "TotalCount": 1}]}]}
        listed = {"items": [{"TotalJobsCount": 1, "SiteNumber": company.board, "SelectedLocationsFacet": "7",
                             "Offset": 0, "SortBy": "POSTING_DATES_DESC", "requisitionList": [
                                 {"Id": "123", "Title": "Data Engineer II"}]}]}
        detail = {"items": [{"Id": "123", "Title": "Data Engineer II", "PrimaryLocation": "India",
                              "PrimaryLocationCountry": "IN",
                              "ExternalDescriptionStr": job().description.replace("Full-time.", ""),
                              "JobSchedule": None}]}
        result = collect(company, http=FakeHttp(company, [initial, listed, detail]))
        self.assertEqual((result.status, result.seen, result.eligible), ("incomplete", 1, 0))
        self.assertEqual(result.failure_kind, "source_metadata_unavailable")
        self.assertIn("JobSchedule=null", result.errors[0])
        broken = json.loads(json.dumps(listed))
        broken["items"][0]["SelectedLocationsFacet"] = "8"
        with self.assertRaisesRegex(SourceError, "contract mismatch"):
            oracle(company, FakeHttp(company, [initial, broken]))

    def test_sharechat_terminal_count_published_capacity_and_no_created_posting_date(self):
        company = next(c for c in COMPANIES if c.name == "ShareChat")
        row = {"requisitionId": 123, "requisitionTitle": "Data Engineer II",
               "officeLocationNames": ["Bangalore"], "employmentType": "Full-time",
               "yrsOfExpMin": 3, "yrsOfExpMax": 6, "createdDate": "2026-01-01",
               "approvedDate": "2026-02-01"}
        inventory = {"data": {"careersList": [{"data": [row]}], "count": 1, "hasNext": False}}
        detail = {"status": 200, "data": {"activeApplicationCount": 1, "maxActiveApplication": 10,
                  "reqDetailsBO": {"reqId": 123, "reqTitle": row["requisitionTitle"],
                                   "requisitionPublished": True, "jdDisplay": job().description,
                                   "expMin": 3, "expMax": 6, "locationList": [{"office": "Bangalore"}]}}}
        result = collect(company, http=FakeHttp(company, [inventory, detail], "<html>Public application</html>"))
        self.assertEqual((result.status, result.seen, result.eligible), ("complete", 1, 1))
        self.assertIsNone(result.jobs[0].posted)
        detail["data"]["maxActiveApplication"] = 1
        self.assertFalse(verify(result.jobs[0], FakeHttp(company, [detail])))
        detail["data"]["maxActiveApplication"] = 10
        detail["data"]["reqDetailsBO"]["requisitionPublished"] = False
        self.assertFalse(verify(result.jobs[0], FakeHttp(company, [detail])))
        changed = json.loads(json.dumps(inventory))
        changed["data"].update(count=2, hasNext=False)
        with self.assertRaisesRegex(SourceError, "count mismatch"):
            sharechat(company, FakeHttp(company, [changed]))
        for minimum in (False, 1.5, float("inf"), float("nan")):
            changed["data"]["careersList"][0]["data"][0]["yrsOfExpMin"] = minimum
            with self.assertRaisesRegex(SourceError, "minimum experience"):
                sharechat(company, FakeHttp(company, [changed]))

    def test_workday_custom_country_facet_not_unrelated_india_value(self):
        company = Company("Example", "https://example.wd5.myworkdayjobs.com/External", "workday")
        initial = {"total": 2000, "jobPostings": [], "facets": [
            {"facetParameter": "jobFamilyGroup", "values": [{"descriptor": "India", "id": "not-country"}]},
            {"facetParameter": "custom_country", "descriptor": "Country",
             "values": [{"descriptor": "India", "id": "india-country"}]}]}
        http = FakeHttp(company, [initial, {"total": 0, "jobPostings": []}])
        self.assertEqual(workday(company, http, company.career_url)[0], [])
        self.assertEqual(http.calls[1][1]["appliedFacets"], {"custom_country": ["india-country"]})

    def test_google_style_base_href_resolves_actual_detail_path(self):
        company = replace(self.company, kind="portal")
        http = PagesHttp(company, [
            '<base href="https://example.com/careers/"><a href="jobs/results/123-engineer">Role</a>',
            "<h1>Data Engineer II</h1>"])
        result = collect(company, max_pages=2, http=http)
        self.assertEqual(http.calls[1][0], "https://example.com/careers/jobs/results/123-engineer")
        self.assertEqual(result.status, "incomplete")
        with self.assertRaises(SourceError):
            Http(company).allowed("https://other.example.net/careers/")

    def test_apple_embedded_json_pagination_and_true_unknowns(self):
        company = replace(self.company, kind="apple")
        def page(identifier, requisition=None):
            data = {"search": {"totalRecords": 2, "searchResults": [{
                "id": requisition or "POST-" + identifier, "reqId": requisition,
                "positionId": identifier, "postingTitle": "Data Engineer II",
                "jobSummary": "Design backend APIs.", "standardWeeklyHours": 40,
                "locations": [{"name": "Bengaluru", "countryID": "iso-country-IND"}]}]}}
            return '<script>window.state=JSON.parse(' + json.dumps(json.dumps(data)) + ');</script>' + \
                   '<a href="/en-in/details/' + (requisition or identifier) + '/data-engineer">Role</a>'
        http = PagesHttp(company, [page("123"), page("124")])
        jobs, _ = apple(company, http)
        self.assertEqual([j.job_id for j in jobs], ["123", "124"])
        self.assertIn("page=2", http.calls[1][0])
        self.assertEqual(jobs[0].country, "IND")
        self.assertIsNone(jobs[0].posted)
        self.assertIsNone(jobs[0].employment)
        self.assertFalse(evaluate(jobs[0], require_verified=False))
        with self.assertRaisesRegex(SourceError, "repeated page"):
            apple(company, PagesHttp(company, [page("123"), page("123")]))
        with self.assertRaisesRegex(SourceError, "official detail URL"):
            apple(company, PagesHttp(company, [page("123").split("<a ")[0]]))
        variant = page("123", "123-0321")
        jobs, _ = apple(company, PagesHttp(company, [variant, page("124")]))
        self.assertEqual(jobs[0].job_id, "123-0321")
        self.assertIn("/details/123-0321/", jobs[0].url)

    def test_atlassian_count_agreement_and_role_specific_location(self):
        company = replace(self.company, kind="atlassian")
        listing = '<p>1 jobs</p><a href="/company/careers/details/123">Data Engineer II</a>'
        detail = '<script>window.countryCode="IN";</script><h1>Data Engineer II</h1>' + \
                 '<p>Engineering | San Francisco, United States | Remote, Remote</p>'
        jobs, _ = atlassian(company, PagesHttp(company, [listing, detail]))
        self.assertIn("United States", jobs[0].location)
        self.assertIsNone(jobs[0].country)
        self.assertIsNone(jobs[0].employment)
        self.assertFalse(evaluate(jobs[0], require_verified=False))
        with self.assertRaisesRegex(SourceError, "does not match"):
            atlassian(company, PagesHttp(company, [listing.replace("1 jobs", "2 jobs")]))

    def test_parent_company_redirect_cannot_supply_other_brand_jobs(self):
        company = Company("Zomato", "https://www.eternal.com/careers/", trusted_hosts=("www.eternal.com",))
        result = collect(company, http=FakeHttp(company, page="<h1>Careers at Eternal</h1>"))
        self.assertEqual(result.failure_kind, "company_feed_unavailable")
        self.assertEqual(result.jobs, [])

    def test_current_structured_requirements_override_stale_feed_metadata(self):
        base = {"@type": "JobPosting", "title": "Data Engineer II", "identifier": {"value": "123"},
                "jobLocation": {"address": {"addressCountry": "IN", "addressLocality": "Pune"}}}
        for changes in ({"description": "Full-time. 10 years of data engineering experience."},
                        {"description": job().description, "employmentType": "Contract"}):
            page = '<h1>Data Engineer II</h1><form>123 Apply now</form><script type="application/ld+json">' + \
                   json.dumps(dict(base, **changes)) + "</script>"
            self.assertFalse(verify(job(), FakeHttp(self.company, page=page)))

    def test_dynamic_portal_never_claims_complete(self):
        company = replace(self.company, kind="portal")
        result = collect(company, http=FakeHttp(company, page="<h1>Careers</h1>"))
        self.assertEqual(result.status, "incomplete")
        self.assertIn("cannot prove", result.errors[0])

    def test_smartrecruiters_paginates_and_checks_totals(self):
        def row(identifier):
            return {"id": identifier, "name": "Accountant", "company": {"identifier": "Example"}}
        http = FakeHttp(self.company, [{"totalFound": 2, "content": [row("1")]},
                                       {"totalFound": 2, "content": [row("2")]}])
        jobs, _ = smartrecruiters(self.company, http, "Example")
        self.assertEqual(jobs, [])
        self.assertIn("offset=1", http.calls[1][0])
        http = FakeHttp(self.company, [{"totalFound": 2, "content": [row("1")]},
                                       {"totalFound": 3, "content": [row("2")]}])
        with self.assertRaisesRegex(SourceError, "changed during pagination"):
            smartrecruiters(self.company, http, "Example")

    def test_expired_structured_deadline_is_not_accepting(self):
        value = {"@type": "JobPosting", "title": "Data Engineer II",
                 "identifier": {"value": "123"}, "validThrough": "2000-01-01T00:00:00Z"}
        page = '<h1>Data Engineer II</h1><form>123 Apply now</form>' + \
               '<script type="application/ld+json">' + json.dumps(value) + '</script>'
        self.assertFalse(verify(job(), FakeHttp(self.company, page=page)))

    def test_structured_metadata_has_no_synthetic_id_or_date(self):
        value = {"title": "Data Engineer II", "identifier": {"value": "A123"},
                 "description": "Full-time", "jobLocation": {"address": {
                     "addressCountry": "IN", "addressLocality": "Pune"}}}
        result = structured_job(self.company, value, "https://example.com/job/123")
        self.assertIsNone(result.posted)
        self.assertEqual(result.job_id, "A123")
        del value["identifier"]
        with self.assertRaisesRegex(SourceError, "no explicit ID"):
            structured_job(self.company, value, "https://example.com/job/123")


class StoreTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.store = Store(self.temp.name)

    def tearDown(self):
        self.store.close()
        self.temp.cleanup()

    def save(self, jobs, status="complete"):
        for item in jobs:
            evaluate(item)
        return self.store.save_run(self.store.start_run(), [coverage(jobs, status)])

    def test_persistence_updates_dedup_and_new_id_reopen(self):
        first = self.save([job()])
        row = self.store.db.execute("SELECT first_discovered FROM jobs").fetchone()[0]
        self.store.claim(first)
        self.store.resolve(first, "accepted", "provider-message-id")
        self.assertIsNone(self.save([job(updated="2026-11-30", url="https://example.com/new/123")]))
        self.assertEqual(self.store.db.execute("SELECT first_discovered FROM jobs").fetchone()[0], row)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM urls").fetchone()[0], 2)
        self.save([])
        self.assertIsNone(self.save([job()]))  # Same ID reopened never renotifies.
        self.assertIsNotNone(self.save([job(job_id="124", url="https://example.com/jobs/124")]))
        self.assertIsNotNone(self.save([job(job_id="125")]))  # New ID even with reused URL.

    def test_unknown_failures_do_not_mark_inactive_or_digest_stale(self):
        self.save([job()])
        self.save([], "failed")
        self.assertEqual(self.store.db.execute("SELECT active FROM jobs").fetchone()[0], 1)
        self.assertIsNone(self.store.pending())
        self.save([])
        self.assertEqual(self.store.db.execute("SELECT active FROM jobs").fetchone()[0], 0)

    def test_pending_refresh_loses_eligibility_and_no_empty_email(self):
        self.save([job()])
        export_pending(self.store)
        self.save([job(title="Senior Data Engineer", description="5 years experience")])
        self.assertIsNone(export_pending(self.store))
        self.assertFalse((Path(self.temp.name) / "pending-digest.html").exists())
        self.assertIsNone(render([]))

    def test_review_never_enters_outbox_and_targeted_scope_preserves_history(self):
        self.save([job()])
        self.store.save_run(self.store.start_run(), [
            Coverage("Example", "complete", "https://example.com/careers",
                     scope="targeted_keyword_queries")])
        self.assertEqual(self.store.db.execute("SELECT active FROM jobs").fetchone()[0], 1)
        self.assertIsNone(self.save([job(title="Senior Data Engineer", description="Build APIs.")]))
        export_pending(self.store)
        review = json.loads((Path(self.temp.name) / "needs-review.json").read_text(encoding="utf-8"))
        self.assertEqual(len(review["jobs"]), 1)
        self.assertFalse(review["email_eligible"])

    def test_reclassification_preserves_source_observation_time_and_history(self):
        candidate = job(description="3 years experience. We are looking for an embedded software engineer.")
        run = self.store.start_run()
        self.store.save_run(run, [coverage([candidate])])
        before = tuple(self.store.db.execute(
            "SELECT first_discovered,last_checked FROM jobs").fetchone())
        self.assertIsNone(self.store.reclassify_latest())
        self.assertEqual(tuple(self.store.db.execute(
            "SELECT first_discovered,last_checked FROM jobs").fetchone()), before)
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM runs").fetchone()[0], 1)
        self.assertEqual(self.store.db.execute("SELECT eligible FROM coverage").fetchone()[0], 0)

    def test_reclassification_does_not_retry_failed_delivery_without_new_source_run(self):
        identifier = self.save([job()])
        self.store.claim(identifier)
        self.store.resolve(identifier, "not-accepted")
        self.assertIsNone(self.store.reclassify_latest())
        self.assertEqual(self.store.db.execute("SELECT status FROM outbox WHERE id=?",
                                               (identifier,)).fetchone()[0], "failed")

    def test_uncertain_sends_not_retried_and_not_marked_sent(self):
        identifier = self.save([job()])
        self.store.claim(identifier)
        self.store.recover()
        self.assertIsNone(self.save([job()]))
        self.assertEqual(self.store.db.execute("SELECT notification_status FROM jobs").fetchone()[0], "uncertain")
        with self.assertRaises(StateError):
            self.store.claim(identifier)
        self.store.resolve(identifier, "accepted", "confirmed-provider-id")
        self.assertIsNone(self.save([job()]))

    def test_definite_rejection_retries_after_new_verified_run(self):
        identifier = self.save([job()])
        self.store.claim(identifier)
        self.store.resolve(identifier, "not-accepted")
        self.assertIsNone(self.store.pending())
        self.assertIsNotNone(self.save([job()]))
        self.assertEqual(self.store.db.execute("SELECT notification_status FROM jobs").fetchone()[0], "pending")

    def test_accepted_requires_receipt(self):
        identifier = self.save([job()])
        self.store.claim(identifier)
        with self.assertRaises(StateError):
            self.store.resolve(identifier, "accepted")
        self.assertEqual(self.store.db.execute("SELECT notification_status FROM jobs").fetchone()[0], "sending")

    def test_atomic_run_rollback(self):
        identifier = self.store.start_run()
        with self.assertRaises(sqlite3.IntegrityError):
            self.store.save_run(identifier, [coverage([job()]), coverage([job(job_id="456")])])
        self.assertEqual(self.store.db.execute("SELECT COUNT(*) FROM jobs").fetchone()[0], 0)
        self.store.recover()
        self.assertEqual(self.store.db.execute("SELECT status FROM runs").fetchone()[0], "interrupted")

    def test_lock_excludes_concurrent_operation(self):
        with run_lock(self.temp.name):
            with self.assertRaises(StateError):
                with run_lock(self.temp.name):
                    pass

    def test_state_survives_reopen(self):
        identifier = self.save([job()])
        self.store.close()
        self.store = Store(self.temp.name)
        self.assertEqual(self.store.pending()["id"], identifier)


class DigestTests(unittest.TestCase):
    def test_html_escaping_unknowns_subject_and_connector_contract(self):
        candidate = job(title='Data Engineer II <script>alert("x")</script>',
                        description="Backend services <img src=x>", url="https://example.com/jobs/123?a=1&b=2")
        payload = render([candidate], "2026-11-30")
        self.assertEqual(payload["subject"], "New Data Engineer Job Openings in India - 2026-11-30 - 1")
        self.assertIn("&lt;script&gt;", payload["body"]["content"])
        self.assertNotIn("<script>", payload["body"]["content"])
        self.assertIn("a=1&amp;b=2", payload["body"]["content"])
        self.assertIn("Posted Date", payload["body"]["content"])
        self.assertIn("Unavailable", payload["body"]["content"])
        connector = connector_payload(payload)
        self.assertNotIn("to", connector)
        self.assertEqual(connector["contentType"], "HTML")

    def test_canonical_preserves_identity_and_removes_tracking(self):
        self.assertEqual(canonical("https://example.com/job?gh_jid=123&utm_source=x#apply"),
                         "https://example.com/job?gh_jid=123")
        with self.assertRaises(ValueError):
            render([job(url="javascript:alert(1)")])

    def test_amazon_example_urls_and_technology_ranking(self):
        for identifier, slug in (
            ("10597620", "sde-ii-global-trade-foundations"),
            ("10607560", "software-development-engineer-ii-prime-video-sports"),
            ("10579528", "software-dev-engineer-ii-amazon-detail-page"),
            ("3198115", "sde-ii-backend-cross-border-shopping-experience")):
            url = "https://www.amazon.jobs/en/jobs/" + identifier + "/" + slug
            self.assertEqual(canonical(url + "?cmpid=example&ss=paid&utm_source=linkedin.com"), url)
        low, high = job(job_id="low", description="3 years experience in Elixir."), job(
            job_id="high", description="3 years experience. Databricks SQL PySpark and ETL.")
        evaluate(low)
        evaluate(high)
        payload = render([low, high])
        self.assertGreater(high.fit_score, low.fit_score)
        self.assertIn("Databricks", high.matched_skills)
        self.assertLess(payload["body"]["content"].index(">high<"), payload["body"]["content"].index(">low<"))

    def test_every_run_dispatches_all_monitored_companies(self):
        with tempfile.TemporaryDirectory() as directory:
            with patch("job_tracker.__main__.collect", side_effect=lambda c, *args, **kwargs: Coverage(
                    c.name, "complete", c.career_url)) as collector, patch("sys.stderr"), patch("sys.stdout"):
                self.assertEqual(main(["--state-dir", directory, "run"]), 0)
                self.assertEqual({call.args[0].name for call in collector.call_args_list},
                                 {c.name for c in COMPANIES})


if __name__ == "__main__":
    unittest.main()
