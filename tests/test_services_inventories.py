import copy
import html
import json
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from job_tracker.models import Company, Job
from job_tracker.services_inventories import (
    CAPGEMINI_API, PUBLICIS_API, THOUGHTWORKS_API, THOUGHTWORKS_SEARCH,
    capgemini, publicis_sapient, thoughtworks, verify_services,
)
from job_tracker.sources import Http, SourceError, collect


CAP = Company("Capgemini", "https://www.capgemini.com/in-en/careers/", "capgemini",
              trusted_hosts=("cg-jobstream-api.azurewebsites.net", "careers.capgemini.com"))
PS = Company("Publicis Sapient", "https://careers.publicissapient.com/", "publicis_sapient",
             trusted_hosts=("sapient-publicisgroupe.icims.com",))
TW = Company("Thoughtworks", "https://www.thoughtworks.com/en-in/careers", "thoughtworks")
TW_ID = "62de561f-b140-49df-97ff-33c488077598"
DESCRIPTION = "Build backend services and APIs. Required qualifications: 3 years software experience."


def fixture(owner, responses=(), pages=()):
    http = Mock(spec=Http)
    http.company = owner
    http.json.side_effect = list(responses)
    http.get.side_effect = list(pages)
    http.allowed.side_effect = Http(owner).allowed
    return http


def cap_row(number=123, title="Software Engineer II"):
    return {"id": f"{number}-en_GB_SAPBTP", "_id": f"{number}-en_GB_SAPBTP",
            "ref": f"{number}-en_GB", "source_ref": f"en-in:{number}-en_GB",
            "country_code": "en-in", "country_name": "", "brand": "Capgemini",
            "location": "Bangalore", "title": title, "description": DESCRIPTION,
            "status": "1", "deleted_at": "", "contract_type": "Permanent",
            "apply_job_url": f"https://careers.capgemini.com/job/Bangalore-Software-Engineer/{number}99/",
            "indexed_at": "2026-12-01T11:16:06Z"}


def cap_page(rows, total=None):
    return {"count": len(rows) if total is None else total,
            "total": len(rows) if total is None else total, "data": rows, "timed_out": None}


def cap_detail(row=None, employment=None):
    row = row or cap_row()
    app_id = urlsplit(row["apply_job_url"]).path.rstrip("/").rsplit("/", 1)[1]
    raw = (f'<h1>{row["title"]}</h1><script>window.config={{"internalId":"{row["ref"]}"}}</script>'
           '<span data-careersite-propertyid="shifttype">Permanent</span>'
           f'<a href="/talentcommunity/apply/{app_id}/?locale=en_GB">Apply now »</a>')
    if employment:
        raw += '<script type="application/ld+json">' + json.dumps({
            "@type": "JobPosting", "title": row["title"], "identifier": row["ref"],
            "employmentType": employment,
            "jobLocation": {"address": {"addressCountry": "India"}}}) + "</script>"
    return row["apply_job_url"], raw


def ps_row(identifier="2026-144911", title="Software Engineer II"):
    requisition = "-".join(identifier.split("-")[:2])
    return {"id": identifier, "jobId": requisition, "name": title,
            "typeOfEmployment": "Full-time", "countryName": "India",
            "displayLocation": "Gurgaon, Haryana, India", "releasedDate": "2026-07-22T06:23:00Z",
            "jobDetailUrl": f"/job-details/{identifier}-software-engineer-ii-gurgaon",
            "jobUrl": f'https://sapient-publicisgroupe.icims.com/jobs/{identifier.split("-")[1]}/job/login'}


def ps_page(rows, total=None, offset=0, size=50):
    return {"responseHeader": {"status": 0, "zkConnected": True,
                              "params": {"fq": 'countryName:("India")', "q": "*", "qt": "/search",
                                         "start": str(offset), "rows": str(size)}},
            "response": {"numFound": len(rows) if total is None else total,
                         "numFoundExact": True, "start": offset, "docs": rows}}


def ps_detail(row=None, **changes):
    row = row or ps_row()
    props = {":type": "ps-redesign/components/jobDetails", "title": row["name"],
             "description": "Job ID: " + row["jobId"] + " | Gurgaon, Haryana, India | Full-time",
             "countryName": "India", "typeOfEmployment": "Full-time",
             "releasedDate": row["releasedDate"],
             "jobDescriptionSection": {"body": "<p>Build backend services and APIs.</p>"},
             "qualificationDescriptionSection": {"body": "<p>3 years software experience.</p>"},
             "additionalInformationSection": {"body": ""},
             "companyDetailsSection": {"body": "<p>Publicis Sapient</p>"},
             "primaryCta": {"ctaLabel": "Apply now", "ctaLinkUrl": row["jobUrl"]},
             "expiredJobText": "<h1>Job not found</h1>"}
    props.update(changes)
    raw = ('<script type="application/ld+json">{"description":"invalid \\x26escape"}</script>'
           '<div id="job-details-id" data-react-props="' +
           html.escape(json.dumps(props), quote=True) + '"></div>')
    return "https://careers.publicissapient.com" + row["jobDetailUrl"], raw


def tw_row():
    return {"country": "India", "sourceSystemId": TW_ID, "name": "Software Engineer II",
            "location": "Bangalore, Karnataka", "updatedAt": "26-11-2026", "locationType": "Hybrid"}


def tw_page(rows=None):
    return {"jobs": [tw_row()] if rows is None else rows,
            "countriesLocationsMap": {"India": ["Bangalore"], "Australia": ["Melbourne"]}}


def tw_landing():
    return THOUGHTWORKS_SEARCH, (
        f'<div data-jobs-url="{THOUGHTWORKS_API}" data-job-page-path="{THOUGHTWORKS_SEARCH}/job" '
        'data-runmode="publish" data-country-code="in"></div>')


def tw_detail():
    url = THOUGHTWORKS_SEARCH + "/" + TW_ID
    return url, (f'<link rel="canonical" href="{url}"><h1>Software Engineer II</h1>'
                 '<h2>Job responsibilities</h2><p>Build backend software services and APIs.</p>'
                 '<h2>Job qualifications</h2><p>3 years software experience.</p>'
                 '<h2>Other things to know</h2><a href="#apply-job">Apply now</a>'
                 '<div class="cmp-job-application__iframe" data-country="India">'
                 f'<div id="ashby_embed" data-jid="{TW_ID}"></div></div>')


class ServicesInventoriesTests(unittest.TestCase):
    def test_collect_verifies_review_candidates_without_clearing_real_failures(self):
        row = ps_row(title="Software Engineer")
        for changes, reviewed, rejection in (
                ({}, 1, "Needs review: stated required experience unavailable"),
                ({"typeOfEmployment": "Permanent"}, 0, "Full-time employment unavailable"),
                ({"primaryCta": None}, 0, "Official detail/application verification unavailable")):
            http = fixture(PS, [ps_page([row])], [ps_detail(
                row, qualificationDescriptionSection={"body": "Experience building backend services."},
                **changes)])

            def dispatch(owner, client, max_pages):
                jobs, source = publicis_sapient(owner, client)
                return jobs, source, True, []

            # Support both the pending integration and the native services dispatch.
            with self.subTest(changes=changes), patch(
                    "job_tracker.sources.portal", side_effect=dispatch), patch(
                    "job_tracker.sources.verify", wraps=verify_services) as verify:
                result = collect(PS, http=http)
                self.assertEqual((result.seen, result.eligible, result.needs_review), (1, 0, reviewed))
                self.assertEqual(result.status, "complete" if reviewed else "incomplete")
                self.assertEqual(result.jobs[0].verified, bool(reviewed))
                self.assertEqual(result.jobs[0].rejection, rejection)
                self.assertIsNone(result.jobs[0].minimum_experience)
                self.assertEqual(verify.call_count, reviewed)
                if reviewed:
                    self.assertEqual(result.jobs[0].tier, "needs_review")
                    self.assertIn("Explicit full-time employment", result.jobs[0].evidence)
                self.assertEqual(http.get.call_count, 1)

    def test_capgemini_pagination_counts_and_unknown_permanent_not_posted(self):
        rows = [cap_row(n, "Principal Engineer") for n in (1, 2)] + [cap_row(3)]
        http = fixture(CAP, [cap_page(rows[:2], 3), cap_page(rows[2:], 3)],
                       [cap_detail(rows[2])])
        with patch("job_tracker.services_inventories.PAGE_SIZE", 2):
            jobs, source = capgemini(CAP, http)
        self.assertEqual(source, CAPGEMINI_API)
        self.assertEqual((http.seen_count, http.enumerated), (3, 3))
        self.assertEqual([parse_qs(urlsplit(c.args[0]).query)["page"]
                          for c in http.json.call_args_list], [["1"], ["2"]])
        self.assertEqual(jobs[0].employment, "Permanent")
        self.assertIsNone(jobs[0].posted)
        self.assertEqual(jobs[0].rejection, "Full-time employment unavailable")
        self.assertIn("Full-time employment unavailable", http.discovery_errors[0])

    def test_capgemini_drift_duplicates_and_short_pages_preserve_progress(self):
        first = cap_page([cap_row(1), cap_row(2)], 3)
        for last in (cap_page([cap_row(3)], 4), cap_page([], 3),
                     cap_page([dict(cap_row(1), title="Different title")], 3)):
            with self.subTest(last=last):
                http = fixture(CAP, [first, last])
                with patch("job_tracker.services_inventories.PAGE_SIZE", 2), self.assertRaises(SourceError):
                    capgemini(CAP, http)
                self.assertEqual(http.seen_count, 2)
                self.assertEqual(len(http.partial_jobs), 2)

    def test_capgemini_live_duplicate_and_count_drift_still_verify_unique_candidates(self):
        rows = [cap_row(n) for n in (1, 2, 3)]
        pages = [cap_page(rows[:2], 3), cap_page([rows[1], rows[2]], 4)]
        http = fixture(CAP, pages, [cap_detail(row, "FULL_TIME") for row in rows])
        with patch("job_tracker.services_inventories.PAGE_SIZE", 2):
            result = collect(CAP, http=http)
        self.assertEqual((result.status, result.seen, result.eligible), ("incomplete", 3, 3))
        self.assertEqual(http.get.call_count, 3)
        self.assertTrue(any("repeated identical" in message for message in result.errors))
        self.assertTrue(any("total changed" in message for message in result.errors))
        self.assertTrue(any("unique count" in message for message in result.errors))

    def test_capgemini_rejects_bad_query_country_status_brand_identity_and_scope(self):
        for field, value in (("country_code", "en-us"),
                             ("country_name", "United States"), ("status", "0"),
                             ("ref", "999-en_GB"),
                             ("apply_job_url", "https://careers.capgemini.com/search/"),
                             ("apply_job_url", "https://example.com/job/Engineer/123/")):
            row = dict(cap_row(), **{field: value})
            with self.subTest(field=field, value=value), self.assertRaises(SourceError):
                capgemini(CAP, fixture(CAP, [cap_page([row])]))
        for changes in ({"total": 2}, {"timed_out": True}, {"count": True}, {"count": 5001}):
            with self.subTest(changes=changes), self.assertRaises(SourceError):
                capgemini(CAP, fixture(CAP, [dict(cap_page([]), **changes)]))

    def test_verified_capgemini_group_brands_share_the_published_inventory(self):
        rows = [dict(cap_row(i), brand=brand) for i, brand in enumerate(
            ("Capgemini", "Capgemini Engineering", "Capgemini Invent"), 1)]
        http = fixture(CAP, [cap_page(rows)], [cap_detail(row, "FULL_TIME") for row in rows])
        jobs, _ = capgemini(CAP, http)
        self.assertEqual(len(jobs), 3)
        self.assertEqual(http.discovery_errors, [])
        self.assertEqual(http.seen_count, 3)

    def test_capgemini_other_india_cities_do_not_abort_or_infer_country_from_locale(self):
        nonsoftware = dict(cap_row(1, "Cement Manufacturing Industry Consultant"),
                           location="Gandhinagar")
        candidate = dict(cap_row(2), location="Gandhinagar")
        http = fixture(CAP, [cap_page([nonsoftware, candidate])],
                       [cap_detail(candidate, "FULL_TIME")])
        result = collect(CAP, http=http)
        self.assertEqual((result.status, result.seen, result.eligible), ("complete", 2, 1))
        self.assertEqual(result.jobs[0].country, "India")
        self.assertEqual(http.get.call_count, 1)
        raw = cap_detail(candidate)[1]
        http = fixture(CAP, [cap_page([candidate])], [(candidate["apply_job_url"], raw)])
        jobs, _ = capgemini(CAP, http)
        self.assertIsNone(jobs[0].country)
        self.assertEqual(jobs[0].rejection, "India location unverified; remote alone is insufficient")
        self.assertIn("India location unverified", http.discovery_errors[0])

    def test_unverified_group_brand_does_not_discard_later_verified_employer_records(self):
        rows = [dict(cap_row(1), brand="Unverified affiliate"), cap_row(2)]
        http = fixture(CAP, [cap_page(rows)], [cap_detail(rows[1], "FULL_TIME")])
        jobs, _ = capgemini(CAP, http)
        self.assertEqual([job.job_id for job in jobs], [rows[1]["id"]])
        self.assertEqual(http.seen_count, 2)
        self.assertEqual(http.discovery_failure_kind, "source_record_unavailable")
        self.assertIn("Unverified affiliate", http.discovery_errors[0])

    def test_detail_verification_does_not_stop_at_one_hundred_candidates(self):
        rows = [ps_row("2026-" + str(i)) for i in range(1, 102)]
        pages = [ps_page(rows[start:start + 50], 101, start) for start in range(0, 101, 50)]
        http = fixture(PS, pages, [ps_detail(row) for row in rows])
        jobs, _ = publicis_sapient(PS, http)
        self.assertEqual((len(jobs), http.get.call_count), (101, 101))
        self.assertEqual(http.discovery_errors, [])

    def test_capgemini_custom_verifier_requires_exact_reference_title_apply_and_country(self):
        row = cap_row()
        http = fixture(CAP, [cap_page([row])], [cap_detail(row, "FULL_TIME")])
        jobs, _ = capgemini(CAP, http)
        job = jobs[0]
        self.assertTrue(verify_services(job, http, http.application_cache[job.job_id]))
        self.assertEqual(http.get.call_count, 1)
        final, raw = cap_detail(row, "FULL_TIME")
        for bad in (raw.replace('"123-en_GB"', '"999-en_GB"'),
                    raw.replace("<h1>Software Engineer II</h1>", "<h1>Other role</h1>"),
                    raw.replace("/apply/12399/", "/apply/999/"),
                    raw.replace('href="/talentcommunity/', 'href="http://careers.capgemini.com/talentcommunity/'),
                    raw.replace('href="/talentcommunity/', 'href="https://careers.capgemini.com:8443/talentcommunity/'),
                    raw.replace('"India"', '"United States"')):
            with self.subTest(raw=bad), self.assertRaises(SourceError):
                verify_services(job, http, (final, bad))
        with self.assertRaises(SourceError):
            verify_services(job, http, ("https://careers.capgemini.com/search/", raw))
        job.employment = "FULL_TIME"
        self.assertFalse(verify_services(job, http, cap_detail(row)))
        self.assertEqual(job.employment, "Permanent")

    def test_publicis_location_documents_share_requisition_but_keep_distinct_identity(self):
        rows = [ps_row("2026-170913-1184524"), ps_row("2026-170913-1184527"),
                ps_row("2026-144911")]
        http = fixture(PS, [ps_page(rows[:2], 3, size=2), ps_page(rows[2:], 3, 2, 2)],
                       [ps_detail(row) for row in rows])
        with patch("job_tracker.services_inventories.PAGE_SIZE", 2):
            jobs, source = publicis_sapient(PS, http)
        self.assertEqual(source, PUBLICIS_API)
        self.assertEqual([j.job_id for j in jobs], [r["id"] for r in rows])
        self.assertEqual((http.seen_count, http.enumerated), (3, 3))
        self.assertEqual(http.discovery_errors, [])
        self.assertEqual([parse_qs(urlsplit(c.args[0]).query)["start"]
                          for c in http.json.call_args_list], [["0"], ["2"]])
        for job in jobs:
            self.assertTrue(verify_services(job, http, http.application_cache[job.job_id]))
            self.assertIn("3 years", job.required_qualifications)
            self.assertTrue(job.url.startswith("https://careers.publicissapient.com/job-details/"))

    def test_publicis_drift_duplicates_and_short_pages_preserve_partial_jobs(self):
        first = ps_page([ps_row("2026-1"), ps_row("2026-2")], 3, size=2)
        for last in (ps_page([ps_row("2026-3")], 4, 2, 2),
                     ps_page([ps_row("2026-1")], 3, 2, 2), ps_page([], 3, 2, 2)):
            with self.subTest(last=last):
                http = fixture(PS, [first, last])
                with patch("job_tracker.services_inventories.PAGE_SIZE", 2), self.assertRaises(SourceError):
                    publicis_sapient(PS, http)
                self.assertEqual((http.seen_count, len(http.partial_jobs)), (2, 2))

    def test_publicis_checks_exact_query_and_country(self):
        base = ps_page([ps_row()])
        for change in ("status", "zkConnected", "numFoundExact", "start", "fq", "rows", "q",
                       "partialResults", "country"):
            bad = copy.deepcopy(base)
            if change == "status":
                bad["responseHeader"]["status"] = 1
            elif change == "zkConnected":
                bad["responseHeader"]["zkConnected"] = False
            elif change == "numFoundExact":
                bad["response"]["numFoundExact"] = False
            elif change == "start":
                bad["response"]["start"] = 1
            elif change in ("fq", "rows", "q"):
                bad["responseHeader"]["params"][change] = "unexpected"
            elif change == "country":
                bad["response"]["docs"][0]["countryName"] = None
            else:
                bad["responseHeader"]["partialResults"] = True
            with self.subTest(change=change), self.assertRaises(SourceError):
                publicis_sapient(PS, fixture(PS, [bad]))

    def test_publicis_unknown_employment_not_assumed_and_metadata_errors_explicit(self):
        for changes in ({"typeOfEmployment": "Permanent"},
                        {"qualificationDescriptionSection": {"body": ""}},
                        {"title": "Another role"}):
            http = fixture(PS, [ps_page([ps_row()])], [ps_detail(**changes)])
            jobs, _ = publicis_sapient(PS, http)
            self.assertTrue(http.discovery_errors)
            self.assertTrue(jobs[0].rejection)
            self.assertFalse(jobs[0].verified)

    def test_publicis_verifier_uses_component_not_broken_jsonld_or_expiry_template(self):
        http = fixture(PS, [ps_page([ps_row()])], [ps_detail()])
        jobs, _ = publicis_sapient(PS, http)
        job = jobs[0]
        self.assertTrue(verify_services(job, http, http.application_cache[job.job_id]))
        for changes in (
                {"description": "Job ID: 2026-999 | Gurgaon, India | Full-time"},
                {"countryName": "United States"},
                {"primaryCta": {"ctaLabel": "Apply now", "ctaLinkUrl":
                               "https://sapient-publicisgroupe.icims.com/jobs/999/job/login"}},
                {"primaryCta": {"ctaLabel": "Apply now", "ctaLinkUrl":
                               "https://other.icims.com/jobs/144911/job/login"}},
                {"jobDescriptionSection": {"body": "This position is no longer available."}},
                {"primaryCta": None}):
            with self.subTest(changes=changes), self.assertRaises(SourceError):
                verify_services(job, http, ps_detail(**changes))
        final, raw = ps_detail()
        with self.assertRaises(SourceError):
            verify_services(job, http, (final + "/other", raw))
        self.assertEqual(http.get.call_count, 1)

    def test_publicis_official_detail_scope_and_listing_identity(self):
        for changes in (
                {"jobDetailUrl": "https://evil.example/job-details/2026-144911-title"},
                {"jobDetailUrl": "/job-details/2026-999-other"},
                {"jobDetailUrl": "/job-search"},
                {"jobId": "2026-999"},
                {"jobUrl": "https://sapient-publicisgroupe.icims.com/jobs/999/job/login"}):
            with self.subTest(changes=changes), self.assertRaises(SourceError):
                publicis_sapient(PS, fixture(PS, [ps_page([dict(ps_row(), **changes)])]))

    def test_thoughtworks_published_array_is_explicitly_incomplete_and_updated_not_posted(self):
        http = fixture(TW, [tw_page()], [tw_landing(), tw_detail()])
        jobs, source = thoughtworks(TW, http)
        self.assertEqual(source, THOUGHTWORKS_API)
        self.assertEqual(http.seen_count, 1)
        self.assertIn("coverage cannot be proven", http.discovery_errors[0])
        self.assertIn("Full-time employment unavailable", http.discovery_errors[1])
        self.assertEqual(jobs[0].updated, "2026-11-26")
        self.assertIsNone(jobs[0].posted)
        self.assertIsNone(jobs[0].employment)
        self.assertFalse(verify_services(jobs[0], http, http.application_cache[TW_ID]))
        self.assertEqual(http.json.call_args.args, (THOUGHTWORKS_API,))

    def test_thoughtworks_duplicates_unknown_country_date_and_new_pagination_fail(self):
        for value in (tw_page([tw_row(), tw_row()]),
                      tw_page([dict(tw_row(), country="")]),
                      tw_page([dict(tw_row(), country="Unknown")]),
                      tw_page([dict(tw_row(), location="London")]),
                      tw_page([dict(tw_row(), updatedAt="2026-11-26")]),
                      tw_page([dict(tw_row(), sourceSystemId="not-a-uuid")]),
                      dict(tw_page(), hasMore=True)):
            with self.subTest(value=value), self.assertRaises(SourceError):
                thoughtworks(TW, fixture(TW, [value], [tw_landing()]))
        rows = [tw_row(), dict(tw_row(), sourceSystemId="bad")]
        http = fixture(TW, [tw_page(rows)], [tw_landing()])
        with self.assertRaises(SourceError):
            thoughtworks(TW, http)
        self.assertEqual((http.seen_count, len(http.partial_jobs)), (1, 1))

    def test_thoughtworks_non_india_rows_not_relabelled(self):
        row = dict(tw_row(), country="Australia", location="Melbourne")
        http = fixture(TW, [tw_page([row])], [tw_landing()])
        jobs, _ = thoughtworks(TW, http)
        self.assertEqual(jobs, [])
        self.assertEqual(http.seen_count, 1)
        self.assertEqual(http.get.call_count, 1)

    def test_thoughtworks_landing_and_application_identity_must_match(self):
        final, raw = tw_landing()
        for bad in (raw.replace(THOUGHTWORKS_API, "https://example.com/api"),
                    raw.replace('/jobs/job"', '/other/job"'), raw.replace('"publish"', '"author"')):
            http = fixture(TW, [], [(final, bad)])
            with self.subTest(raw=bad), self.assertRaises(SourceError):
                thoughtworks(TW, http)
            http.json.assert_not_called()
        http = fixture(TW, [tw_page()], [tw_landing(), tw_detail()])
        jobs, _ = thoughtworks(TW, http)
        final, raw = tw_detail()
        for bad in (raw.replace('data-jid="' + TW_ID, 'data-jid="wrong'),
                    raw.replace('data-country="India"', 'data-country="Australia"'),
                    raw.replace("<h1>Software Engineer II</h1>", "<h1>Other title</h1>")):
            with self.subTest(raw=bad), self.assertRaises(SourceError):
                verify_services(jobs[0], http, (final, bad))

    def test_unscoped_verification_urls_are_rejected_before_fetching(self):
        for owner, identifier, kind, url in (
                (CAP, "123-en_GB_SAPBTP", "capgemini", "https://careers.capgemini.com/search/"),
                (PS, "2026-144911", "publicis_sapient",
                 "https://careers.publicissapient.com/job-details/2026-999-other"),
                (TW, TW_ID, "thoughtworks", THOUGHTWORKS_SEARCH + "/different")):
            http = fixture(owner)
            job = Job(owner.name, identifier, "Software Engineer II", url, "India", DESCRIPTION,
                      source_kind=kind)
            with self.subTest(kind=kind), self.assertRaises(SourceError):
                verify_services(job, http)
            http.get.assert_not_called()

    def test_detail_budget_and_rate_limit_are_explicit_without_bypass(self):
        rows = [ps_row("2026-1"), ps_row("2026-2")]
        http = fixture(PS, [ps_page(rows)], [ps_detail(rows[0])])
        with patch("job_tracker.services_inventories.MAX_DETAILS", 1):
            jobs, _ = publicis_sapient(PS, http)
        self.assertEqual(http.get.call_count, 1)
        self.assertIn("safety limit", jobs[1].rejection)
        self.assertTrue(http.discovery_errors)
        for kind in ("source_rate_limited", "portal_unavailable"):
            http = fixture(PS, [ps_page(rows)])
            http.get.side_effect = SourceError("HTTP 429/403", kind)
            with self.subTest(kind=kind), self.assertRaises(SourceError):
                publicis_sapient(PS, http)
            self.assertEqual(http.get.call_count, 1)
            self.assertEqual((http.seen_count, len(http.partial_jobs)), (2, 2))

    def test_existing_role_filter_excludes_nonsoftware_and_other_levels(self):
        rows = [ps_row("2026-" + str(i), title) for i, title in enumerate(
            ("Principal Engineer", "Data Analyst", "Data Engineer", "Data Engineering",
             "Software Engineer III", "Software Engineer II"), 1)]
        http = fixture(PS, [ps_page(rows)], [ps_detail(rows[-1])])
        jobs, _ = publicis_sapient(PS, http)
        self.assertEqual([j.title for j in jobs], ["Software Engineer II"])
        self.assertEqual(http.seen_count, 6)


if __name__ == "__main__":
    unittest.main()
