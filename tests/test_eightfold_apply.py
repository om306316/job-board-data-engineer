import copy
import html
import json
import unittest
from dataclasses import replace
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from job_tracker.eightfold_apply import VERIFIED_COMPANIES, collect_inventory, verify
from job_tracker.models import Company, Job
from job_tracker.sources import Http, SourceError, collect


OWNER = VERIFIED_COMPANIES[0]
BASE = "https://portal.careers.hsbc.com"
DOMAIN = "hsbc.com"


def position(pid=563774612728223, requisition="68999", title="Software Engineer II"):
    return {
        "id": pid, "name": title, "posting_name": title,
        "location": "Bangalore, Karnataka, India", "locations": ["Bangalore, Karnataka, India"],
        "ats_job_id": requisition, "display_job_id": requisition, "type": "ATS",
        "job_description": "", "canonicalPositionUrl": BASE + "/careers/job/" + str(pid),
        "isPrivate": False, "custom_data": {"brand": "HSBC", "postedDate": None},
    }


def detail(row):
    value = copy.deepcopy(row)
    value.update({
        "job_description": "<p>Required qualifications: 3 years of software development experience.</p>",
        "apply_redirect_url": (
            "https://career2.successfactors.eu/careers?company=hsbcholdin"
            "&career_ns=job_application&src=Eightfold&career_job_req_id=" + row["display_job_id"]
            + "&lang=en_GB"),
        "custom_JD": {"enable": True, "data_fields": {
            "jobid": [row["display_job_id"]], "jobType": ["Full Time"], "workStyle": ["Hybrid Worker"]}},
    })
    return value


def bootstrap(data):
    return '<code id="smartApplyData" style="display:none;">' + html.escape(json.dumps(data)) + "</code>"


def landing():
    return bootstrap({"domain": DOMAIN, "count": 169, "positions": [position()]})


def job_page(row, **overrides):
    posting = {
        "@context": "http://schema.org", "@type": "JobPosting",
        "title": row["name"], "description": "Required qualifications: 3 years of software development experience.",
        "employmentType": "FULL_TIME", "hiringOrganization": {"name": "HSBC", "sameAs": DOMAIN},
        "jobLocation": {"address": {"addressCountry": {"name": "IN"},
                                    "addressLocality": "Bengaluru", "addressRegion": "KA,IN"}},
        "url": row["canonicalPositionUrl"] + "-software-engineer-ii-bangalore?domain=hsbc.com",
        "datePosted": "2026-12-01T06:55:38", "validThrough": "2099-12-01T06:55:38",
    }
    posting.update(overrides)
    return (bootstrap({"domain": DOMAIN, "pid": row["id"], "singleview": True,
                       "isFallback": False, "positions": [row]})
            + '<script type="application/ld+json">' + json.dumps(posting) + "</script>")


def page(rows, total=None):
    return {
        "domain": DOMAIN, "count": len(rows) if total is None else total, "positions": rows,
        "location_used": "India", "location_user": ["India", "remote,India"],
        "fuzzyResultsReturned": False, "isSubQuery": True,
        "query": {"query": None, "location": "India", "department": [], "skill": [],
                  "seniority": [], "pid": "", "skills": [], "businessArea": [], "jobType": [],
                  "workStyle": [], "brand": [], "locations": []},
    }


def fixture(pages=None, row=None, metadata=None, raw=None, opened=True):
    row = row or position()
    pages = [page([row])] if pages is None else pages
    metadata = detail(row) if metadata is None else metadata
    raw = job_page(row) if raw is None else raw
    http = Mock(spec=Http)
    http.company = OWNER
    http.allowed.side_effect = Http(OWNER).allowed

    def get(url, payload=None):
        http.allowed(url)
        if url == OWNER.career_url:
            return url, landing()
        if url == row["canonicalPositionUrl"]:
            return url, raw
        raise AssertionError("Unexpected GET " + url)

    def fetch(url, payload=None):
        http.allowed(url)
        parts = urlsplit(url)
        query = parse_qs(parts.query)
        if parts.path == "/api/apply/v2/jobs":
            return pages[int(query["start"][0]) // 10]
        if parts.path == "/api/apply/v2/jobs/" + str(row["id"]):
            return metadata
        if parts.path == "/api/apply/v2/jobs/open":
            return {str(row["id"]): opened}
        raise AssertionError("Unexpected JSON GET " + url)

    http.get.side_effect, http.json.side_effect = get, fetch
    return http


def candidate(row=None):
    row = row or position()
    return Job(OWNER.name, row["display_job_id"], row["name"], row["canonicalPositionUrl"],
               row["location"], "", source_kind="eightfold_apply",
               verification_url=BASE + "/api/apply/v2/jobs/" + str(row["id"]) + "?domain=" + DOMAIN)


def collector_result(http):
    def dispatch(owner, client, max_pages):
        jobs, source = collect_inventory(owner, client)
        return jobs, source, True, []

    # Bridge dispatch only, leaving the collector gate, reader and verifier real.
    with patch("job_tracker.sources.portal", side_effect=dispatch), patch(
            "job_tracker.sources.verify", wraps=verify) as live_verify:
        result = collect(replace(OWNER, kind="portal"), http=http)
        return result, live_verify.call_count


class EightfoldApplyTests(unittest.TestCase):
    def test_observed_root_contract_hydrates_exact_published_metadata(self):
        http = fixture()
        jobs, source = collect_inventory(OWNER, http)
        self.assertEqual(len(jobs), 1)
        job = jobs[0]
        self.assertEqual((job.job_id, job.title, job.country, job.employment),
                         ("68999", "Software Engineer II", "IN", "Full Time"))
        self.assertEqual(job.url, position()["canonicalPositionUrl"])
        self.assertEqual(job.arrangement, "Hybrid Worker")
        self.assertEqual(job.posted, "2026-12-01T06:55:38")
        self.assertIsNone(job.level)
        self.assertIsNone(job.updated)
        self.assertFalse(job.verified)
        self.assertIn("3 years", job.required_qualifications)
        self.assertEqual((http.seen_count, http.enumerated, http.discovery_errors), (1, 1, []))
        self.assertEqual(source, BASE + "/api/apply/v2/jobs?domain=hsbc.com&location=India")

    def test_pagination_enumerates_non_candidates_and_uses_start_and_num(self):
        rows = [position(100 + i, str(i + 1), "Accountant") for i in range(11)]
        http = fixture([page(rows[:10], 11), page(rows[10:], 11)])
        jobs, _ = collect_inventory(OWNER, http)
        self.assertEqual(jobs, [])
        self.assertEqual((http.seen_count, http.enumerated), (11, 11))
        queries = [parse_qs(urlsplit(c.args[0]).query) for c in http.json.call_args_list]
        self.assertEqual([q["start"] for q in queries], [["0"], ["10"]])
        self.assertTrue(all(q["num"] == ["10"] and q["location"] == ["India"] for q in queries))
        self.assertEqual(http.get.call_count, 1)

    def test_observed_additional_india_location_uses_mixed_case_country_code(self):
        row = position(title="Accountant")
        row["locations"].append("Hyderabad, TG, In")
        http = fixture([page([row])])
        self.assertEqual(collect_inventory(OWNER, http)[0], [])
        self.assertEqual(http.enumerated, 1)

    def test_observed_india_search_can_include_multicountry_role_with_foreign_primary(self):
        row = position(title="Principal Engineer - Identity and Access Management")
        row["location"] = "London, United Kingdom"
        row["locations"] = ["London, United Kingdom", "Hyderabad, Telangana, India",
                            "Pune, Maharashtra, India", "Kraków, Poland", "Sheffield, UK"]
        http = fixture([page([row])])
        self.assertEqual(collect_inventory(OWNER, http)[0], [])
        self.assertEqual(http.enumerated, 1)

    def test_truncation_changed_total_and_duplicate_ids_preserve_progress(self):
        rows = [position(100 + i, str(i + 1), "Accountant") for i in range(11)]
        duplicate_req = copy.deepcopy(rows[10])
        duplicate_req["display_job_id"] = duplicate_req["ats_job_id"] = "1"
        cases = [
            [page(rows[:9], 11)],
            [page(rows[:10], 11), page([], 11)],
            [page(rows[:10], 11), page(rows[10:], 12)],
            [page(rows[:10], 11), page([duplicate_req], 11)],
        ]
        for pages in cases:
            with self.subTest(pages=pages):
                http = fixture(pages)
                with self.assertRaises(SourceError):
                    collect_inventory(OWNER, http)
                self.assertEqual(http.seen_count, 0 if len(pages) == 1 else 10)
                self.assertEqual(http.partial_jobs, [])

    def test_live_churn_retains_verified_candidates_without_claiming_complete(self):
        rows = [position()] + [position(100 + i, str(i + 1), "Accountant") for i in range(10)]
        http = fixture([page(rows[:10], 11), page([rows[0], rows[10]], 12)])
        result = collect(OWNER, http=http)
        self.assertEqual((result.status, result.seen, result.eligible), ("incomplete", 11, 1))
        self.assertEqual(result.failure_kind, "incomplete_enumeration")
        self.assertTrue(result.jobs[0].verified)
        self.assertTrue(any("total changed" in error for error in result.errors))
        self.assertTrue(any("repeated identical" in error for error in result.errors))

    def test_partial_candidate_metadata_survives_later_page_failure(self):
        rows = [position()] + [position(100 + i, str(i + 1), "Accountant") for i in range(9)]
        http = fixture([page(rows, 11), page([], 11)])
        with self.assertRaisesRegex(SourceError, "pagination"):
            collect_inventory(OWNER, http)
        self.assertEqual(http.seen_count, 10)
        self.assertEqual(len(http.partial_jobs), 1)
        self.assertEqual(http.partial_jobs[0].employment, "Full Time")
        self.assertFalse(http.partial_jobs[0].verified)

    def test_strict_total_and_query_scope(self):
        for changes in ({"count": True}, {"count": None}, {"count": 10001}, {"count": -1},
                        {"domain": "other.com"}, {"location_used": "United States"},
                        {"fuzzyResultsReturned": True},
                        {"query": {"location": "India", "query": "software"}},
                        {"query": {"location": "India", "department": ["Engineering"]}},
                        {"query": {"location": "India", "pid": "123"}}):
            with self.subTest(changes=changes):
                data = page([position()])
                data.update(changes)
                with self.assertRaises(SourceError):
                    collect_inventory(OWNER, fixture([data]))

    def test_empty_inventory_requires_explicit_zero_and_verified_bootstrap(self):
        http = fixture([page([], 0)])
        self.assertEqual(collect_inventory(OWNER, http)[0], [])
        self.assertEqual(http.seen_count, 0)
        http = fixture([page([], 0)])
        http.get.side_effect = lambda url: (url, "<html>Loading jobs</html>")
        with self.assertRaisesRegex(SourceError, "bootstrap"):
            collect_inventory(OWNER, http)
        http.json.assert_not_called()

    def test_unverified_companies_cannot_be_enabled_by_guessing_domains(self):
        for name, url, domain in (
                ("Lam Research", "https://lamresearch.eightfold.ai/careers", "lamresearch.com"),
                ("Infineon", "https://jobs.infineon.com/careers", "infineon.com"),
                ("GlobalFoundries", "https://careers.gf.com/careers", "globalfoundries.com")):
            http = fixture()
            with self.assertRaisesRegex(SourceError, "Unverified"):
                collect_inventory(Company(name, url, "eightfold_apply", domain), http)
            http.get.assert_not_called()

    def test_all_rows_require_employer_published_identity_and_exact_india_scope(self):
        for changes in (
                {"id": True}, {"ats_job_id": "different"}, {"isPrivate": True},
                {"canonicalPositionUrl": "https://other.eightfold.ai/careers/job/563774612728223"},
                {"canonicalPositionUrl": BASE + "/careers/job/123"},
                {"canonicalPositionUrl": BASE + "/careers/job/563774612728223?domain=other.com"},
                {"locations": ["Bangalore, United States"], "location": "Bangalore, United States"},
                {"locations": ["Bangalore"], "location": "Bangalore"}):
            with self.subTest(changes=changes):
                row = position(title="Accountant")
                row.update(changes)
                with self.assertRaises((SourceError, ValueError)):
                    collect_inventory(OWNER, fixture([page([row])]))

    def test_detail_identity_and_schema_scope_are_not_assumed(self):
        for key, value in (("id", 1), ("display_job_id", "wrong"), ("name", "Other title")):
            metadata = detail(position())
            metadata[key] = value
            with self.subTest(key=key), self.assertRaises(SourceError):
                collect_inventory(OWNER, fixture(metadata=metadata))
        for changes in (
                {"title": "Different software engineer"},
                {"hiringOrganization": {"name": "Other", "sameAs": DOMAIN}},
                {"hiringOrganization": {"name": "HSBC", "sameAs": "other.com"}},
                {"jobLocation": {"address": {"addressCountry": {"name": "US"}}}},
                {"url": BASE + "/careers/job/123"},
                {"employmentType": "PART_TIME"}):
            with self.subTest(changes=changes), self.assertRaises(SourceError):
                collect_inventory(OWNER, fixture(raw=job_page(position(), **changes)))

    def test_unknown_employment_remains_unknown_and_coverage_incomplete(self):
        metadata = detail(position())
        metadata["custom_JD"]["data_fields"]["jobType"] = []
        http = fixture(metadata=metadata, raw=job_page(position(), employmentType=None))
        jobs, _ = collect_inventory(OWNER, http)
        self.assertIsNone(jobs[0].employment)
        self.assertIsNone(jobs[0].level)
        self.assertEqual(jobs[0].rejection, "Full-time employment unavailable")
        self.assertEqual(http.discovery_failure_kind, "source_metadata_unavailable")
        self.assertEqual(len(http.discovery_errors), 1)
        self.assertEqual(http.enumerated, 1)

    def test_absent_country_and_description_do_not_become_complete(self):
        for missing in ("country", "description"):
            metadata = detail(position())
            overrides = {}
            if missing == "country":
                overrides["jobLocation"] = {"address": {}}
            else:
                metadata["job_description"] = ""
            http = fixture(metadata=metadata, raw=job_page(position(), **overrides))
            jobs, _ = collect_inventory(OWNER, http)
            self.assertTrue(http.discovery_errors)
            self.assertFalse(jobs[0].verified)

    def test_unknown_experience_and_level_keep_otherwise_in_scope_inventory_incomplete(self):
        row = position(title="Software Engineer")
        metadata = detail(row)
        metadata["job_description"] = "<p>Build reliable backend services.</p>"
        http = fixture(row=row, metadata=metadata)
        jobs, _ = collect_inventory(OWNER, http)
        self.assertIsNone(jobs[0].minimum_experience)
        self.assertIsNone(jobs[0].level)
        self.assertEqual(http.discovery_failure_kind, "source_metadata_unavailable")
        self.assertIn("experience/level", http.discovery_errors[0])
        self.assertIsNone(jobs[0].rejection)

    def test_collector_verifies_and_counts_financial_review_without_confirming_equivalence(self):
        for unknown_experience in (False, True):
            with self.subTest(unknown_experience=unknown_experience):
                row = position(title="Software Engineer")
                metadata = detail(row)
                if unknown_experience:
                    metadata["job_description"] = "<p>Build reliable backend services.</p>"
                http = fixture(row=row, metadata=metadata)
                result, verification_calls = collector_result(http)
                self.assertEqual(verification_calls, 1)
                self.assertEqual((result.seen, result.eligible, result.needs_review), (1, 0, 1))
                self.assertEqual(result.status, "incomplete" if unknown_experience else "complete")
                job = result.jobs[0]
                self.assertTrue(job.verified)
                self.assertEqual(job.tier, "needs_review")
                self.assertIsNone(job.level)
                self.assertIn("banking/trading rank", job.rejection)
                if unknown_experience:
                    self.assertIsNone(job.minimum_experience)
                    self.assertEqual(result.failure_kind, "source_metadata_unavailable")
                    self.assertTrue(any("experience/level" in error for error in result.errors))

    def test_collector_still_blocks_missing_metadata_and_failed_acceptance_prescreens(self):
        for failure in ("employment", "country", "description", "expired"):
            with self.subTest(failure=failure):
                row = position(title="Software Engineer")
                metadata = detail(row)
                overrides = {}
                if failure == "employment":
                    metadata["custom_JD"]["data_fields"]["jobType"] = []
                    overrides["employmentType"] = None
                elif failure == "country":
                    overrides["jobLocation"] = {"address": {}}
                elif failure == "description":
                    metadata["job_description"] = ""
                else:
                    overrides["validThrough"] = "2000-01-01"
                result, verification_calls = collector_result(
                    fixture(row=row, metadata=metadata, raw=job_page(row, **overrides)))
                self.assertEqual(verification_calls, 0)
                self.assertEqual((result.status, result.eligible, result.needs_review),
                                 ("incomplete", 0, 0))
                self.assertTrue(result.jobs[0].rejection)
                self.assertFalse(result.jobs[0].verified)

    def test_schema_can_supply_explicit_employment_without_employer_defaults(self):
        metadata = detail(position())
        metadata["custom_JD"]["data_fields"]["jobType"] = []
        http = fixture(metadata=metadata)
        jobs, _ = collect_inventory(OWNER, http)
        self.assertEqual(jobs[0].employment, "FULL_TIME")
        self.assertEqual(http.discovery_errors, [])

    def test_application_verification_uses_fresh_details_and_explicit_boolean_open_gate(self):
        for status in (True, False, None, 1, "true"):
            with self.subTest(status=status):
                http = fixture(opened=status)
                job = candidate()
                self.assertEqual(verify(job, http), status is True)
                self.assertEqual(job.employment, "Full Time")
                self.assertIsNone(job.level)
                self.assertTrue(http.json.call_args.args[0].endswith("pids=563774612728223"))
                self.assertEqual(http.get.call_count, 1)
                self.assertTrue(all("successfactors" not in c.args[0] for c in http.get.call_args_list))

    def test_stale_identity_closed_expired_shell_and_off_tenant_application_are_rejected(self):
        for changes in ({"validThrough": "2000-01-01"},
                        {"description": "This position is no longer available"}):
            raw = job_page(position(), **changes)
            if "description" in changes:
                raw += "<p>This position is no longer available</p>"
            http = fixture(raw=raw)
            self.assertFalse(verify(candidate(), http))
            self.assertEqual(http.json.call_count, 1)
        for raw in ("<html>Loading jobs</html>", job_page(position()).replace(
                '&quot;isFallback&quot;: false', '&quot;isFallback&quot;: true')):
            with self.subTest(raw=raw), self.assertRaises(SourceError):
                verify(candidate(), fixture(raw=raw))
        for target in (
                "https://other.example/apply/68999",
                "https://career2.successfactors.eu/careers?company=other&career_ns=job_application"
                "&career_job_req_id=68999",
                "https://career2.successfactors.eu/careers?company=hsbcholdin"
                "&career_ns=job_application&career_job_req_id=123"):
            metadata = detail(position())
            metadata["apply_redirect_url"] = target
            with self.subTest(target=target), self.assertRaises(SourceError):
                verify(candidate(), fixture(metadata=metadata))
        job = candidate()
        job.verification_url = job.verification_url.replace(DOMAIN, "other.com")
        http = fixture()
        self.assertFalse(verify(job, http))
        http.json.assert_not_called()

    def test_access_denial_stops_without_an_alternate_endpoint(self):
        for code, kind in ((403, "portal_unavailable"), (429, "source_rate_limited")):
            http = fixture()
            http.json.side_effect = SourceError("HTTP " + str(code), kind)
            with self.subTest(code=code), self.assertRaisesRegex(SourceError, str(code)):
                collect_inventory(OWNER, http)
            self.assertEqual(http.json.call_count, 1)
            self.assertNotIn("pcsx", http.json.call_args.args[0])


if __name__ == "__main__":
    unittest.main()
