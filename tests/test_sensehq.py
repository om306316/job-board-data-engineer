import json
import unittest
from unittest.mock import Mock, patch
from urllib.parse import parse_qs, urlsplit

from job_tracker.models import Company, Job
from job_tracker.sensehq import SEARCH, inventory, verify
from job_tracker.sources import Http, SourceError, collect


LTTS = Company("LTTS", SEARCH + "?page=0&department=LTTS+India&maxExp=100", "sensehq")
DESCRIPTION = "Build backend software services and APIs. Required: 3 years software experience."


def row(identifier=123, title="Software Engineer II"):
    return {"id": identifier, "organization_id": 5058, "department": "LTTS India",
            "title": title, "code": str(identifier + 1000), "job_status": "OPEN",
            "is_active": True, "is_deleted": False, "is_published": True,
            "job_type": "FULLTIME", "location": "Bangalore", "office": {"country": None},
            "description_external": DESCRIPTION, "skills_and_expertise_external": "Python",
            "experience_start": 0, "experience_end": 0, "updated_on": 1796108548068}


def payload(route, query, **props):
    value = {"page": route, "isFallback": False, "query": query,
             "props": {"pageProps": {
                 "organization": {"id": 5058, "name": "LTTS", "subdomain": "ltts"},
                 "preview": False, **props}}}
    return '<script type="application/json">' + json.dumps(value) + "</script>"


def listing(rows, total=None, page=0):
    return payload("/jobs", {"page": str(page), "department": "LTTS India", "maxExp": "100"},
                   jobsData={"rows": rows, "count": len(rows) if total is None else total})


def detail(value=None, **changes):
    value = dict(value or row(), **changes)
    return (payload("/job", {"id": str(value["id"]), "showMainPageLink": "true"}, job=value)
            + '<p>' + value["title"] + '</p><div>' + value["location"]
            + '</div><button type="button">Apply Now</button>')


def client(pages):
    http = Mock(spec=Http)
    http.company = LTTS
    http.allowed.side_effect = Http(LTTS).allowed
    http.get.side_effect = lambda url: (url, pages[url])
    return http


def job():
    return Job("LTTS", "123", "Software Engineer II", SEARCH + "/123",
               "Bangalore", "", source_kind="sensehq")


class SenseTests(unittest.TestCase):
    def test_scoped_pagination_application_cache_and_title_exclusion(self):
        next_url = LTTS.career_url.replace("page=0", "page=1")
        http = client({LTTS.career_url: listing([row()], total=2),
                       next_url: listing([row(456, "Data Engineer")], total=2, page=1),
                       job().url: detail()})
        with patch("job_tracker.sensehq.PAGE_SIZE", 1):
            result = collect(LTTS, http=http)
        self.assertEqual((result.status, result.seen, result.eligible), ("complete", 2, 1))
        self.assertEqual(http.get.call_count, 3)
        self.assertIsNone(result.jobs[0].posted)
        self.assertIsNone(result.jobs[0].country)
        self.assertEqual(result.jobs[0].minimum_experience, 3)
        self.assertTrue(result.jobs[0].updated.startswith("2026-"))
        queries = [parse_qs(urlsplit(call.args[0]).query) for call in http.get.call_args_list[:2]]
        self.assertEqual([q["page"] for q in queries], [["0"], ["1"]])

    def test_exact_native_employer_and_active_application_are_required(self):
        for changes in ({"id": 999}, {"organization_id": 999},
                        {"department": "Other department"}, {"title": "Different title"},
                        {"job_status": "CLOSED"}, {"is_active": False},
                        {"is_deleted": True}, {"is_published": False}):
            with self.subTest(changes=changes), self.assertRaises(SourceError):
                verify(job(), client({}), (job().url, detail(**changes)))
        for raw in (detail().replace("Apply Now", "Unavailable"),
                    detail().replace('"preview": false', '"preview": true'),
                    detail().replace('<button type="button">', '<button disabled type="button">'),
                    detail().replace('<button type="button">', '<button aria-disabled="true">'),
                    detail().replace("<p>Software Engineer II</p>", "<p>Other title</p>")):
            with self.subTest(raw=raw), self.assertRaises(SourceError):
                verify(job(), client({}), (job().url, raw))
        with self.assertRaises(SourceError):
            Http(LTTS).allowed(SEARCH.replace("ltts.", "unrelated."))

    def test_throttled_detail_does_not_retry_later_candidates_through_generic_enrichment(self):
        http = client({})
        http.get.side_effect = [
            (LTTS.career_url, listing([row(), row(456)])),
            SourceError("SenseHQ rate limit", "source_rate_limited"),
        ]
        result = collect(LTTS, http=http)
        self.assertEqual((result.status, result.seen, result.eligible), ("incomplete", 2, 0))
        self.assertEqual(http.get.call_count, 2)
        self.assertTrue(all(not value.verified and value.rejection for value in result.jobs))

    def test_unset_native_experience_does_not_override_real_description(self):
        value = job()
        self.assertTrue(verify(value, client({}), (value.url, detail())))
        self.assertEqual(value.minimum_experience, 3)
        unknown = row(title="Software Engineer")
        unknown["description_external"] = "Build backend software services and APIs."
        value = job()
        value.title = unknown["title"]
        self.assertTrue(verify(value, client({}), (value.url, detail(unknown))))
        self.assertEqual(value.tier, "needs_review")
        self.assertIsNone(value.minimum_experience)
        value = job()
        self.assertTrue(verify(value, client({}), (value.url, detail(
            description_external="Build backend software APIs.", experience_start=3, experience_end=5))))
        self.assertEqual(value.minimum_experience, 3)

    def test_unknown_employment_and_foreign_country_are_not_promoted(self):
        for changes in ({"job_type": "Permanent"},
                        {"location": "London", "office": {"country": "United Kingdom"}}):
            with self.subTest(changes=changes):
                self.assertFalse(verify(job(), client({}), (job().url, detail(**changes))))

    def test_query_changes_short_pages_and_conflicting_ids_are_incomplete(self):
        first = listing([row()], total=2)
        next_url = LTTS.career_url.replace("page=0", "page=1")
        for last in (listing([], total=2, page=1),
                     listing([row(title="Different title")], total=2, page=1),
                     listing([row(456)], total=2, page=1).replace("LTTS India", "Other department")):
            with self.subTest(last=last), patch("job_tracker.sensehq.PAGE_SIZE", 1):
                result = collect(LTTS, http=client({LTTS.career_url: first, next_url: last}))
                self.assertEqual((result.status, result.seen, result.eligible), ("incomplete", 1, 0))

    def test_duplicate_inventory_still_verifies_exact_fresh_candidate(self):
        next_url = LTTS.career_url.replace("page=0", "page=1")
        http = client({LTTS.career_url: listing([row()], total=2),
                       next_url: listing([row()], total=2, page=1), job().url: detail()})
        with patch("job_tracker.sensehq.PAGE_SIZE", 1):
            result = collect(LTTS, http=http)
        self.assertEqual((result.status, result.seen, result.eligible), ("incomplete", 1, 1))
        self.assertTrue(any("repeated identical" in e for e in result.errors))

    def test_listing_description_gaps_do_not_discard_later_verifiable_jobs(self):
        candidate = dict(row(), description_external=None)
        excluded = dict(row(456, "Data Engineer"), description_external="")
        http = client({LTTS.career_url: listing([candidate, excluded]), job().url: detail()})
        result = collect(LTTS, http=http)
        self.assertEqual((result.status, result.seen, result.eligible), ("complete", 2, 1))
        http = client({LTTS.career_url: listing([candidate]),
                       job().url: detail(description_external=None)})
        result = collect(LTTS, http=http)
        self.assertEqual((result.status, result.eligible), ("incomplete", 0))
        self.assertEqual(result.failure_kind, "source_metadata_unavailable")

    def test_unknown_or_malformed_native_metadata_is_not_silently_defaulted(self):
        for changes in ({"experience_start": True}, {"experience_end": "3"},
                        {"office": []}, {"updated_on": False}, {"code": {}},
                        {"job_type": False}, {"workplace_type": []}):
            with self.subTest(changes=changes), self.assertRaises(SourceError):
                verify(job(), client({}), (job().url, detail(**changes)))
        with self.assertRaises(SourceError):
            verify(job(), client({}), (LTTS.career_url, detail()))
        value = job()
        value.url = value.url.replace("ltts.", "unrelated.")
        with self.assertRaises(SourceError):
            verify(value, client({}))

    def test_optional_metadata_can_really_be_unavailable(self):
        value = job()
        self.assertTrue(verify(value, client({}), (value.url, detail(
            office=None, updated_on=None, experience_start=None, experience_end=None, code=None))))
        self.assertIsNone(value.country)
        self.assertIsNone(value.updated)
        self.assertIsNone(value.posted)
        self.assertEqual(value.minimum_experience, 3)

    def test_verified_zero_inventory_is_distinct_from_missing_payload(self):
        self.assertEqual(collect(LTTS, http=client({LTTS.career_url: listing([])})).status, "complete")
        self.assertEqual(collect(LTTS, http=client({LTTS.career_url: "<p>Jobs</p>"})).status, "failed")


if __name__ == "__main__":
    unittest.main()
