import copy
import json
import unittest
from unittest.mock import Mock

from job_tracker.companies import COMPANIES
from job_tracker.eligibility import evaluate
from job_tracker.models import Company, Job
from job_tracker.official_inventories import (
    deshaw, flight_records, goldman, ibm_keyword, jibe, juspay, kula, optiver, quadeye, verify_inventory,
)
from job_tracker.sources import Http, Page, SourceError, atlassian, collect


def company(name):
    return next(c for c in COMPANIES if c.name == name)


def http_fixture(owner, responses=(), pages=()):
    http = Mock(spec=Http)
    http.company = owner
    http.json.side_effect = list(responses)
    http.get.side_effect = list(pages)
    http.allowed.side_effect = Http(owner).allowed
    return http


def candidate(name="Goldman Sachs", title="Software Engineer II"):
    return Job(name, "123", title, "https://higher.gs.com/roles/123_GS_MID_CAREER",
               "Hyderabad, India", "3 years in software engineering. Build backend services and APIs.",
               employment="Full-time", verified=True)


def next_page(props):
    return '<script id="__NEXT_DATA__" type="application/json">' + json.dumps(
        {"props": {"pageProps": props}}) + "</script>"


def flight_page(values, texts=None):
    stream = ':HL["stylesheet"]\r\n'
    for identifier, value in (texts or {}).items():
        stream += identifier + ":T" + format(len(value.encode("utf-8")), "x") + "," + value
    for identifier, value in values.items():
        stream += identifier + ":" + json.dumps(value, ensure_ascii=False) + "\r\n"
    return "<script>self.__next_f.push(" + json.dumps([1, stream], ensure_ascii=False) + ")</script>"


def deshaw_value():
    return {"id": 123, "displayName": "Software Engineer II", "jobUrl": "Software-Engineer-II-123",
            "activeOnJobsListing": True, "validToDate": None, "datePosted": "2099-01-01",
            "jobDescription": {"websiteDescription": "3 years of software development experience."},
            "jobMetadata": {"workStatus": "Regular FT", "isExploratory": False,
                            "jobLocations": [{"name": "Hyderabad"}]}}


def ibm_row(identifier, title="Principal Engineer - Confluent"):
    return {"_id": "not-the-requisition-id", "_source": {
        "title": title, "url": "https://careers.ibm.com/careers/JobDetail?jobId=" + str(identifier),
        "description": "Build software with Confluent Kafka.", "field_keyword_19": "Bangalore, IN",
        "field_keyword_17": "Remote"}}


def ibm_results(rows, total=None):
    return {"timed_out": False, "_shards": {"total": 20, "successful": 20, "failed": 0},
            "hits": {"total": {"value": len(rows) if total is None else total, "relation": "eq"},
                     "hits": rows}}


def ibm_http(responses, details=(), landing="https://www.ibm.com/careers/search?q=confluent"):
    return http_fixture(company("Confluent"), responses, [(landing, "<h1>Search jobs</h1>"), *details])


def ibm_detail(requisition="123", years=3, employment="FULL_TIME", **changes):
    url = "https://careers.ibm.com/en_US/careers/JobDetail?jobId=" + requisition
    title = "Software Engineer II - Confluent"
    posting = {"@type": "JobPosting", "title": title, "description": "Build backend services and APIs.",
               "jobLocation": {"address": {"addressCountry": "India", "addressLocality": "Bangalore"}}}
    if employment:
        posting["employmentType"] = employment
    posting.update(changes)
    raw = '<h1>' + title + '</h1><h2>Required technical and professional expertise</h2><p>' + str(
        years) + '+ years of software development experience.</p><a href="/en_US/careers/Login?jobId=' + (
        requisition) + '">Apply now</a><script type="application/ld+json">' + json.dumps(posting) + "</script>"
    return url, raw


class InventoryTests(unittest.TestCase):
    def test_ibm_full_india_inventory_does_not_relabel_confluent_roles(self):
        owner = Company("IBM", "https://www.ibm.com/careers/search", "ibm",
                        trusted_hosts=("www-api.ibm.com", "careers.ibm.com"))
        detail_url, raw = ibm_detail()
        raw = raw.replace("Software Engineer II - Confluent", "Software Engineer II")
        http = http_fixture(owner, [ibm_results([
            ibm_row("123", "Software Engineer II"),
            ibm_row("456", "Software Engineer II - Confluent"),
        ])], [(owner.career_url, "<h1>Search jobs</h1>"), (detail_url, raw)])
        result = collect(owner, http=http)
        self.assertEqual((result.status, result.seen, result.eligible), ("complete", 2, 1))
        self.assertEqual([(j.company, j.job_id) for j in result.jobs], [("IBM", "123")])
        payload = http.json.call_args.args[1]
        self.assertEqual(payload["query"]["bool"]["must"][0]["simple_query_string"]["query"], "*")
        self.assertEqual(payload["post_filter"], {"term": {"field_keyword_05": "India"}})

    def test_ibm_observed_india_pagination_counts_requisitions_not_search_index_ids(self):
        http = ibm_http([ibm_results([ibm_row(i) for i in range(30)], 31),
                         ibm_results([ibm_row(30)], 31)])
        rows, _ = ibm_keyword(company("Confluent"), http)
        self.assertEqual(rows, [])
        self.assertEqual(http.seen_count, 31)
        self.assertEqual([call.args[1]["from"] for call in http.json.call_args_list], [0, 30])
        self.assertTrue(all(call.args[1]["post_filter"] == {"term": {"field_keyword_05": "India"}}
                            for call in http.json.call_args_list))
        self.assertTrue(all(call.args[1]["sort"] == [{"_id": "asc"}]
                            for call in http.json.call_args_list))
        self.assertIn("not an exclusive Confluent inventory", http.discovery_errors[0])

    def test_ibm_rejects_repeated_ids_changed_totals_inexact_hits_and_failed_shards(self):
        first = ibm_results([ibm_row(i) for i in range(30)], 31)
        for bad in (ibm_results([ibm_row(0)], 31), ibm_results([ibm_row(30)], 32),
                    ibm_results([], 31)):
            with self.subTest(bad=bad), self.assertRaises(SourceError):
                ibm_keyword(company("Confluent"), ibm_http([first, bad]))
        for key, value in (("timed_out", True), ("_shards", {"total": 20, "successful": 19, "failed": 1}),
                           ("hits", {"total": {"value": 0, "relation": "gte"}, "hits": []})):
            with self.subTest(key=key), self.assertRaises(SourceError):
                ibm_keyword(company("Confluent"), ibm_http([dict(ibm_results([]), **{key: value})]))

    def test_ibm_does_not_assign_generic_ibm_keyword_matches_to_confluent(self):
        row = ibm_row("123", "Software Engineer II")
        http = ibm_http([ibm_results([row])])
        result = collect(company("Confluent"), http=http)
        self.assertEqual((result.status, result.seen, result.eligible), ("incomplete", 1, 0))
        self.assertEqual(result.scope, "employer_published_keyword_query")
        self.assertEqual(result.failure_kind, "targeted_keyword_query")
        self.assertEqual(result.jobs, [])
        self.assertEqual(http.get.call_count, 1)

    def test_ibm_uses_exact_fresh_details_and_preserves_qualifications_outside_jsonld(self):
        row = ibm_row("123", "Software Engineer II - Confluent")
        for years, eligible in ((3, 1), (8, 0)):
            with self.subTest(years=years):
                http = ibm_http([ibm_results([row])], [ibm_detail(years=years)])
                result = collect(company("Confluent"), http=http)
                self.assertEqual(result.eligible, eligible)
                self.assertEqual(result.status, "incomplete")
                self.assertEqual(result.jobs[0].minimum_experience, years)
                self.assertIsNone(result.jobs[0].posted)
                self.assertEqual(http.get.call_count, 2)

    def test_ibm_never_uses_search_summaries_or_regular_as_full_time_evidence(self):
        row = ibm_row("123", "Software Engineer II - Confluent")
        detail = ibm_detail()
        for page in ((detail[0], "<h1>JavaScript is disabled</h1>"), ibm_detail(employment=None)):
            with self.subTest(page=page):
                http = ibm_http([ibm_results([row])], [page])
                result = collect(company("Confluent"), http=http)
                self.assertEqual(result.eligible, 0)
                self.assertFalse(result.jobs[0].verified)
                self.assertIsNone(result.jobs[0].employment)
                self.assertEqual(http.get.call_count, 2)
        with self.assertRaisesRegex(SourceError, "identity mismatch"):
            ibm_keyword(company("Confluent"), ibm_http([ibm_results([row])], [
                ibm_detail(identifier={"value": "another-requisition"})]))

    def test_ibm_redirect_and_official_application_identity_are_required(self):
        with self.assertRaisesRegex(SourceError, "redirect changed"):
            ibm_keyword(company("Confluent"), ibm_http([], landing="https://www.ibm.com/careers/search?q=software"))
        row = ibm_row("123")
        row["_source"]["url"] = "https://unrelated.example/careers/JobDetail?jobId=123"
        with self.assertRaisesRegex(SourceError, "nonofficial detail URL"):
            ibm_keyword(company("Confluent"), ibm_http([ibm_results([row])]))

    def test_turbohire_placeholder_is_explicitly_unavailable_not_silently_ignored(self):
        with self.assertRaises(SourceError) as error:
            Page('<script type="application/ld+json">$GOOGLE_LD</script>')
        self.assertEqual(error.exception.kind, "source_metadata_unavailable")
        self.assertIn("Unexpanded", str(error.exception))
        with self.assertRaisesRegex(SourceError, "Malformed JobPosting JSON-LD"):
            Page('<script type="application/ld+json">{not-json}</script>')

    def test_eternal_referral_only_page_is_not_a_zero_job_inventory(self):
        owner = company("Zomato")
        result = collect(owner, http=http_fixture(owner, pages=[(owner.career_url,
            "<p>We only accept applications through employee referrals.</p>")]))
        self.assertEqual(result.status, "failed")
        self.assertEqual(result.failure_kind, "company_feed_unavailable")
        self.assertIn("employee referrals only", result.errors[0])

    def test_financial_ranks_require_an_explicit_mapping_not_years_alone(self):
        for title in ("Software Engineer", "Analyst - Software Engineering", "Associate Software Engineer"):
            role = candidate(title=title)
            self.assertFalse(evaluate(role))
            self.assertEqual(role.tier, "needs_review")
            self.assertIn("rank", role.rejection)
        self.assertTrue(evaluate(candidate()))
        other = candidate(name="Example", title="Software Engineer")
        self.assertTrue(evaluate(other))
        for changes in ({"location": "London"}, {"employment": "Contract"},
                        {"description": "7+ years in software engineering."}, {"verified": False}):
            role = candidate(title="Software Engineer")
            for key, value in changes.items():
                setattr(role, key, value)
            self.assertFalse(evaluate(role))
            self.assertNotEqual(role.tier, "confirmed")

    def test_years_in_software_engineering_is_not_mistaken_for_unknown(self):
        role = candidate(title="Senior Data Platform Engineer")
        role.description = "Core Qualifications: 7+ years in software engineering."
        self.assertFalse(evaluate(role))
        self.assertEqual(role.minimum_experience, 7)
        self.assertIn("exceeds", role.rejection)

    def test_atlassian_employment_token_is_not_a_location(self):
        owner = company("Atlassian")
        listing = '1 jobs <a href="/company/careers/details/123">Software Engineer II</a>'
        detail = "<h1>Software Engineer II</h1><p>Engineering | Bengaluru, India | Full-Time</p>"
        http = http_fixture(owner, pages=[(owner.career_url, listing),
                                         ("https://www.atlassian.com/company/careers/details/123", detail)])
        rows, _ = atlassian(owner, http)
        self.assertEqual(rows[0].employment, "Full-Time")
        self.assertEqual(rows[0].location, "Bengaluru, India")

    def test_kula_flight_byte_lengths_public_membership_and_unknowns(self):
        owner = company("Acko")
        row = {"id": 123, "account_id": 7, "title": "Software Engineer II", "listed": True,
               "on_career_page": True, "is_confidential": False, "kind": "internal_and_external",
               "launch_at": "2024-01-01T00:00:00Z", "end_at": None,
               "ats_job": {"job_description": "$2", "employment_type": "full_time",
                           "workplace": "office", "offices": [{"location": "Bengaluru, India"}]}}
        data = {"site": {"company_name": "ACKO"}, "container": {
            "accountName": "acko", "jobs": [row], "departments": [], "locations": []}}
        description = "Build caf\u00e9 services. 3 years software experience."
        raw = flight_page({"1": data}, {"2": description})
        raw += '<a href="/acko/123-software-engineer-ii?jobs=true">Apply Now</a>'
        http = http_fixture(owner, pages=[("https://careers.kula.ai/acko?jobs=true", raw)])
        rows, _ = kula(owner, http)
        self.assertIn("caf\u00e9", rows[0].description)
        self.assertEqual(rows[0].posted, row["launch_at"])
        self.assertIsNone(rows[0].country)
        self.assertEqual(http.enumerated, 1)
        row["is_confidential"] = True
        raw = flight_page({"1": data}, {"2": description}) + '<a href="/acko/123-role">Apply</a>'
        rows, _ = kula(owner, http_fixture(owner, pages=[("https://careers.kula.ai/acko", raw)]))
        self.assertIn("not an explicitly public", rows[0].rejection.lower())

    def test_kula_mismatched_application_set_and_truncated_flight_fail(self):
        raw = flight_page({"1": {"site": {"company_name": "ACKO"}, "container": {
            "accountName": "acko", "jobs": [], "departments": [], "locations": []}}})
        raw += '<a href="/acko/123-role">Apply</a>'
        with self.assertRaises(SourceError):
            kula(company("Acko"), http_fixture(company("Acko"), pages=[("https://careers.kula.ai/acko", raw)]))
        with self.assertRaises(SourceError):
            flight_records('<script>self.__next_f.push([1,"1:Tff,short"])</script>')

    def test_kula_legal_name_requires_explicit_verified_identity_configuration(self):
        owner = Company("Cashfree Payments", "https://careers.kula.ai/cashfree", "kula", "cashfree",
                        employer_names=("Cashfree Payments India Private Limited",))
        raw = flight_page({"1": {"site": {
            "company_name": "Cashfree Payments India Private Limited"}, "container": {
            "accountName": "cashfree", "jobs": [], "departments": [], "locations": []}}})
        rows, _ = kula(owner, http_fixture(owner, pages=[(owner.career_url, raw)]))
        self.assertEqual(rows, [])
        wrong = raw.replace("India Private Limited", "Unverified Subsidiary")
        with self.assertRaisesRegex(SourceError, "employer/account"):
            kula(owner, http_fixture(owner, pages=[(owner.career_url, wrong)]))

    def test_jibe_total_checked_india_pages_reject_repeat_and_wrong_country(self):
        owner = company("SIG")
        def row(identifier, country="India"):
            return {"data": {"req_id": identifier, "slug": identifier, "country": country,
                             "country_code": "IN", "brand": "Susquehanna International Group, LLP",
                             "title": "Software Engineer II", "full_location": "Mumbai, India",
                             "description": "3 years software experience.", "employment_type": "FULL_TIME",
                             "searchable": True, "applyable": True, "internal": False}}
        first = {"totalCount": 2, "jobs": [row("123")]}
        second = {"totalCount": 2, "jobs": [row("124")]}
        http = http_fixture(owner, [first, second])
        rows, _ = jibe(owner, http)
        self.assertEqual(len(rows), 2)
        self.assertIn("page=2", http.json.call_args_list[1].args[0])
        self.assertTrue(all(j.country == "IN" for j in rows))
        for bad in (first, {"totalCount": 2, "jobs": [row("124", "United States")]},
                    {"totalCount": 3, "jobs": [row("124")]}):
            with self.assertRaises(SourceError):
                jibe(owner, http_fixture(owner, [first, bad]))

    def test_goldman_explicit_india_total_and_missing_employment_not_zero_success(self):
        owner = company("Goldman Sachs")
        facet = {"data": {"roleSearchFilters": [{
            "filterCategoryType": {"code": "LOCATION"}, "filters": [{"filter": "India", "count": 1}]}]}}
        role = {"roleId": "123_GS_MID_CAREER", "externalSource": {"sourceId": "123"},
                "jobTitle": "Associate Software Engineer", "corporateTitle": "Associate",
                "locations": [{"city": "Hyderabad", "country": "India"}], "jobType": None}
        search = {"data": {"roleSearch": {"totalCount": 1, "items": [role]}}}
        detail = dict(role, descriptionHtml="3 years of software development experience.",
                      status="POSTED", applyActive=True)
        http = http_fixture(owner, [facet, search, {"data": {"role": detail}}])
        rows, _ = goldman(owner, http)
        self.assertEqual(http.enumerated, 1)
        self.assertIsNone(rows[0].posted)
        self.assertIsNone(rows[0].employment)
        self.assertIn("full-time", http.discovery_errors[0])
        query = http.json.call_args_list[1].args[1]["variables"]["searchQueryInput"]
        self.assertEqual(query["filters"][0]["filters"][0]["filter"], "India")
        broken = copy.deepcopy(search)
        broken["data"]["roleSearch"]["totalCount"] = 2
        with self.assertRaises(SourceError):
            goldman(owner, http_fixture(owner, [facet, broken]))

    def test_goldman_verification_requires_active_exact_identity_and_real_apply_url(self):
        owner, job = company("Goldman Sachs"), candidate()
        job.source_kind = "goldman"
        target = "https://hdpc.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/LateralHiring/job/123/apply/email"
        detail = {"roleId": "123_GS_MID_CAREER",
                  "externalSource": {"sourceId": "123", "externalApplicationUrl": target},
                  "jobTitle": job.title, "corporateTitle": "Associate",
                  "locations": [{"country": "India"}], "jobType": {"description": "Full-time"},
                  "descriptionHtml": job.description, "status": "POSTED", "applyActive": True}
        http = http_fixture(owner, [{"data": {"role": detail}}],
                            [(job.url, "<html>Role</html>"), (target, "<html>Apply</html>")])
        self.assertTrue(verify_inventory(job, http))
        for key, value in (("applyActive", False), ("status", "SCHEDULED"), ("roleId", "another-role")):
            broken = dict(detail, **{key: value})
            self.assertFalse(verify_inventory(job, http_fixture(owner, [{"data": {"role": broken}}])))
        broken = dict(detail, externalSource={"sourceId": "124"})
        with self.assertRaises(SourceError):
            verify_inventory(job, http_fixture(owner, [{"data": {"role": broken}}]))

    def test_goldman_review_candidates_reach_live_verification_without_becoming_confirmed(self):
        owner = company("Goldman Sachs")
        role = {"roleId": "123_GS_MID_CAREER", "externalSource": {"sourceId": "123"},
                "jobTitle": "Associate Software Engineer", "corporateTitle": "Associate",
                "locations": [{"city": "Hyderabad", "country": "India"}],
                "jobType": {"description": "Full-time"}}
        target = "https://hdpc.fa.us2.oraclecloud.com/hcmUI/CandidateExperience/en/sites/LateralHiring/job/123/apply/email"
        detail = dict(role, descriptionHtml="3 years software experience.", status="POSTED",
                      applyActive=True, externalSource={"sourceId": "123", "externalApplicationUrl": target})
        facet = {"data": {"roleSearchFilters": [{
            "filterCategoryType": {"code": "LOCATION"}, "filters": [{"filter": "India", "count": 1}]}]}}
        search = {"data": {"roleSearch": {"totalCount": 1, "items": [role]}}}
        url = "https://higher.gs.com/roles/123_GS_MID_CAREER"
        http = http_fixture(owner, [facet, search, {"data": {"role": detail}}, {"data": {"role": detail}}],
                            [(url, "<html>Role</html>"), (target, "<html>Apply</html>")])
        result = collect(owner, http=http)
        self.assertEqual(result.status, "complete")
        self.assertEqual(result.eligible, 0)
        self.assertEqual(result.needs_review, 1)
        self.assertTrue(result.jobs[0].verified)

    def test_deshaw_never_uses_unlisted_internal_jobs_or_render_dates(self):
        owner, value = company("D. E. Shaw"), deshaw_value()
        props = {"regularJobs": [{"id": 123, "displayName": value["displayName"], "data": value}],
                 "internalJobs": [{"id": 999, "displayName": "Unlisted internal role"}],
                 "regularFilters": {}, "notMainUrl": False, "jobsFetchingError": False}
        rows, _ = deshaw(owner, http_fixture(owner, pages=[(owner.career_url, next_page(props))]))
        self.assertEqual([j.job_id for j in rows], ["123"])
        self.assertIsNone(rows[0].posted)
        self.assertEqual(rows[0].employment, "Full-time (Regular FT)")
        props["jobsFetchingError"] = True
        with self.assertRaises(SourceError):
            deshaw(owner, http_fixture(owner, pages=[(owner.career_url, next_page(props))]))

    def test_deshaw_generic_application_page_is_not_specific_acceptance(self):
        owner = company("D. E. Shaw")
        value = deshaw_value()
        url = "https://www.deshawindia.com/careers/software-engineer-ii-123"
        apply = "https://www.apply.deshawindia.com/ApplicationPage1.html?entity=DESIS"
        raw = next_page({"jobData": value}) + '<a href="' + apply + '">Apply Now</a>'
        role = candidate("D. E. Shaw")
        role.source_kind, role.url = "deshaw", url
        http = http_fixture(owner, pages=[(url, raw), (apply, "<div>Apply Now</div>")])
        self.assertFalse(verify_inventory(role, http))

    def test_quadeye_missing_upstream_total_is_explicitly_incomplete(self):
        owner = company("Quadeye")
        row = {"id": "123", "Posting_Title": "Software Engineer II", "Job_Type": "Full Time",
               "Job_Description": "3 years software experience.", "Job_Location": ["Gurgaon", "New York"],
               "Job_Opening_Status": "In-progress", "Publish": True, "Date_Closed": None}
        http = http_fixture(owner, [{"success": True, "data": [row], "cached": True}])
        rows, _ = quadeye(owner, http)
        self.assertEqual(http.seen_count, 1)
        self.assertIn("more-records", http.discovery_errors[0])
        self.assertIn("Gurgaon; New York", rows[0].location)
        self.assertNotIn("source=", rows[0].url)

    def test_optiver_advances_actual_page_size_and_requires_official_job_id(self):
        owner = company("Optiver")
        outside = {"title": "Software Engineer", "location": "London",
                   "href": "/join-us/jobs/technology/london/software-engineer/"}
        inside = {"title": "Software Engineer II", "location": "Mumbai",
                  "href": "/join-us/jobs/technology/mumbai/software-engineer/"}
        pages = [{"totalCount": 2, "items": [outside]}, {"totalCount": 2, "items": [inside]}]
        posting = {"@type": "JobPosting", "title": inside["title"], "identifier": {"value": "123"},
                   "jobLocation": {"address": {"addressLocality": "Mumbai", "addressCountry": "India"}},
                   "employmentType": "FULL_TIME", "description": "3 years software experience."}
        url = "https://www.optiver.com" + inside["href"]
        raw = '<script type="application/ld+json">' + json.dumps(posting) + "</script>"
        http = http_fixture(owner, pages, [(url, raw)])
        rows, _ = optiver(owner, http)
        self.assertEqual(rows[0].job_id, "123")
        self.assertIn("from=1", http.json.call_args_list[1].args[0])
        posting.pop("identifier")
        raw = '<script type="application/ld+json">' + json.dumps(posting) + "</script>"
        http = http_fixture(owner, pages, [(url, raw)])
        rows, _ = optiver(owner, http)
        self.assertEqual(rows, [])
        self.assertIn("explicit ID", http.discovery_errors[0])

    def test_juspay_inconsistent_global_feed_is_not_no_india_jobs(self):
        owner = company("Juspay")
        http = http_fixture(owner, [{"allJobs": [], "summary": {"count": 0, "totalCount": 1000}}])
        rows, _ = juspay(owner, http)
        self.assertEqual(rows, [])
        self.assertIn("not treated as no India", http.discovery_errors[0])

    def test_turbohire_tenant_scope_does_not_allow_other_employers(self):
        with self.assertRaises(SourceError):
            Http(company("Navi")).allowed("https://someone-else.turbohire.co/dashboardv2")


if __name__ == "__main__":
    unittest.main()
