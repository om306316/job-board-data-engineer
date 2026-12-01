import unittest
from unittest.mock import Mock

from job_tracker.models import Company, canonical
from job_tracker.sources import Http, SourceError, collect
from job_tracker.successfactors import detail, inventory, verify


OWNER = Company("Example", "https://careers.example.com/search/?optionsFacetsDD_country=IN",
                "successfactors")
URL = "https://careers.example.com/job/Bengaluru-Software-Engineer-II/123/"


def listing(start=1, end=1, total=1, identifiers=("123",), next_link=""):
    return ('<span class="paginationLabel">Results <b>' + str(start) + ' - ' + str(end) +
            '</b> of <b>' + str(total) + '</b></span>' + "".join(
                '<a class="jobTitle-link" href="/job/Bengaluru-Software-Engineer-II/' +
                identifier + '/">Software Engineer II</a>' for identifier in identifiers) +
            ('<a href="' + next_link + '">Next</a>' if next_link else ""))


def posting(employment="", apply="123"):
    return ('<meta itemprop="title" content="Unrelated organization">' +
            '<div itemscope itemtype="http://schema.org/JobPosting">' +
            '<span itemprop="jobLocation" itemscope><span itemprop="address" itemscope>' +
            '<meta itemprop="addressLocality" content="Bengaluru">' +
            '<meta itemprop="addressCountry" content="IN"></span></span>' +
            '<meta itemprop="datePosted" content="Tue Dec 01 02:00:00 UTC 2026">' +
            '<span itemprop="title">Software Engineer II</span>' +
            '<span itemprop="description"><p>Build backend software APIs.</p>' +
            '<p>3 years of software development experience.</p></span>' +
            ('<meta itemprop="employmentType" content="' + employment + '">' if employment else "") +
            '</div><a href="/talentcommunity/apply/' + apply + '/?locale=en_US">Apply now</a>')


def http(pages):
    value = Mock(spec=Http)
    value.company = OWNER
    value.get.side_effect = pages
    value.allowed.side_effect = Http(OWNER).allowed
    return value


class SuccessFactorsTests(unittest.TestCase):
    def test_microdata_uses_exact_job_scope_and_keeps_unknown_employment(self):
        job = detail(OWNER, URL, "Software Engineer II", posting())
        self.assertEqual((job.job_id, job.title, job.country), ("123", "Software Engineer II", "IN"))
        self.assertIsNone(job.employment)
        self.assertEqual(job.posted, "2026-12-01T02:00:00+00:00")
        self.assertIn("3 years", job.description)
        self.assertFalse(verify(job, http([]), (URL, posting())))
        self.assertTrue(verify(detail(OWNER, URL, job.title, posting("FULL_TIME")),
                               http([]), (URL, posting("FULL_TIME"))))

    def test_only_exact_live_posting_and_application_are_accepted(self):
        job = detail(OWNER, URL, "Software Engineer II", posting("FULL_TIME"))
        self.assertFalse(verify(job, http([]), (URL, posting("FULL_TIME", "999"))))
        self.assertFalse(verify(job, http([]), (OWNER.career_url, posting("FULL_TIME"))))
        with self.assertRaises(SourceError):
            detail(OWNER, URL, "Different title", posting("FULL_TIME"))

    def test_pagination_requires_exact_ranges_totals_uniqueness_and_filter(self):
        next_url = OWNER.career_url + "&startrow=1"
        first = listing(total=2, next_link=next_url)
        last = listing(2, 2, 2, ("456",))
        value = http([(OWNER.career_url, first), (next_url, last),
                      (URL, posting("FULL_TIME")),
                      (URL.replace("123", "456"), posting("FULL_TIME", "456"))])
        rows, _ = inventory(OWNER, value)
        self.assertEqual(value.seen_count, 2)
        self.assertEqual(len(rows), 2)
        for bad in (listing(2, 2, 3, ("456",)), ""):
            with self.subTest(bad=bad), self.assertRaises(SourceError):
                inventory(OWNER, http([(OWNER.career_url, first), (next_url, bad)]))
        with self.assertRaises(SourceError):
            inventory(OWNER, http([(OWNER.career_url, listing(
                total=2, next_link="https://careers.example.com/search/?startrow=1"))]))

    def test_unknown_full_time_metadata_and_blocked_detail_remain_incomplete(self):
        value = http([(OWNER.career_url, listing()), (URL, posting())])
        rows, _ = inventory(OWNER, value)
        self.assertEqual(len(rows), 1)
        self.assertEqual(value.discovery_failure_kind, "source_metadata_unavailable")
        self.assertIn("full-time", value.discovery_errors[0])

    def test_pagination_requests_actual_published_query_and_retains_sort(self):
        seed = OWNER.career_url + "&q=&sortColumn=referencedate&sortDirection=desc"
        owner = Company("Example", seed, "successfactors")
        next_url = seed + "&startrow=1"
        first = listing(total=2, next_link=next_url) + (
            '<a href="' + canonical(next_url) + '">Mobile next</a>')
        value = http([(seed, first),
                      (next_url, listing(2, 2, 2, ("456",))),
                      (URL, posting("FULL_TIME")),
                      (URL.replace("123", "456"), posting("FULL_TIME", "456"))])
        inventory(owner, value)
        self.assertEqual(value.get.call_args_list[1].args[0], next_url)
        with self.assertRaises(SourceError):
            inventory(owner, http([(seed, listing(total=2, next_link=next_url.replace(
                "sortDirection=desc", "sortDirection=asc")))]))

    def test_unknown_experience_candidate_reaches_collector_live_review(self):
        title = "Software Engineer"
        value = http([(OWNER.career_url, listing().replace("Software Engineer II", title)),
                      (URL, posting("FULL_TIME").replace("Software Engineer II", title).replace(
                          "3 years of software development experience.", ""))])
        result = collect(OWNER, http=value)
        self.assertEqual((result.status, result.eligible, result.needs_review), ("complete", 0, 1))
        self.assertTrue(result.jobs[0].verified)

    def test_live_churn_keeps_verified_candidates_but_never_claims_complete(self):
        next_url = OWNER.career_url + "&startrow="
        value = http([
            (OWNER.career_url, listing(total=3, next_link=next_url + "1")),
            (next_url + "1", listing(2, 2, 4, ("123",), next_url + "2")),
            (next_url + "2", listing(3, 3, 4, ("456",), next_url + "3")),
            (next_url + "3", listing(4, 4, 4, ("789",))),
            (URL, posting("FULL_TIME")),
            (URL.replace("123", "456"), posting("FULL_TIME", "456")),
            (URL.replace("123", "789"), posting("FULL_TIME", "789")),
        ])
        result = collect(OWNER, http=value)
        self.assertEqual((result.status, result.seen, result.eligible), ("incomplete", 3, 3))
        self.assertEqual(result.failure_kind, "incomplete_enumeration")
        self.assertTrue(all(job.verified for job in result.jobs))
        self.assertTrue(any("total changed" in error for error in result.errors))


if __name__ == "__main__":
    unittest.main()
