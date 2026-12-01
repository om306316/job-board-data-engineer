import json
import unittest
from unittest.mock import Mock

from job_tracker.avature import inventory, verify
from job_tracker.models import Company, Job
from job_tracker.sources import Http, SourceError, collect


USI = Company("Deloitte USI", "https://usijobs.deloitte.com/en_US/careersUSI/SearchJobs", "avature")
BLOOMBERG = Company("Bloomberg", "https://bloomberg.avature.net/careers/SearchJobs", "avature")
DESCRIPTION = "3 years of software development experience. Build backend services and APIs."


def job(owner=USI, identifier="123", title="Software Engineer II"):
    base = owner.career_url.removesuffix("/SearchJobs")
    return Job(owner.name, identifier, title, base + "/JobDetail/Software-Engineer/" + identifier,
               "Bengaluru, India", "", source_kind="avature")


def listing(owner=USI, identifier="123", title="Software Engineer II", total=1, offset=0, next_url=""):
    value = job(owner, identifier, title)
    return (f"{offset + 1}-{offset + 1} of {total} results"
            f'<article class="article--result" data-total="{total}">'
            f'<h3><a href="{value.url}">{title}</a></h3>'
            '<div class="article__header__text__subtitle">'
            '<span class="list-item-location">Bengaluru, India</span></div></article>' +
            (f'<a href="{next_url}">Next</a>' if next_url else ""))


def usi_detail(identifier="123", title="Software Engineer II", employment="FULL_TIME",
               description=DESCRIPTION, application=None):
    schema = {"@type": "JobPosting", "identifier": {"value": identifier},
              "title": "Internal recruitment title, not the visible role title",
              "description": description, "employmentType": [employment], "datePosted": "2026-12-01"}
    return (f'<h2>{title}</h2><div class="article__header--locations">'
            '<p>Bengaluru, India</p><p>Pune, India</p></div>'
            '<article class="article--details"><h3>Position Summary</h3>'
            f'<span class="field-value">{description}</span>'
            '<span class="field-value">Company culture, not required role experience.</span></article>'
            f'<p>Requisition code: {identifier}</p>'
            f'<a href="https://usijobs.deloitte.com/en_US/careersUSI/Login?jobId={application or identifier}">'
            'Apply Now</a><script type="application/ld+json">' + json.dumps(schema) + "</script>")


def bloomberg_detail(title="Software Engineer II", location="Bengaluru", identifier="123",
                     description="Full-time. " + DESCRIPTION):
    return (f'<meta property="og:title" content="{title}">'
            f'<div class="article__content__view__field__value">{title}</div>'
            '<div class="article__content__view__field__label">Location</div>'
            f'<div class="article__content__view__field__value">{location}</div>'
            '<h2>Description &amp; Requirements</h2>'
            f'<div class="article__content__view__field__value">{description}</div>'
            '<h2>Accommodations</h2>Unrelated footer.'
            f'<a href="https://bloomberg.avature.net/careers/Login?jobId={identifier}">Apply Now</a>')


def http(owner, pages):
    value = Mock(spec=Http)
    value.company = owner
    value.allowed.side_effect = Http(owner).allowed
    value.get.side_effect = lambda url: (url, pages[url])
    return value


class AvatureTests(unittest.TestCase):
    def test_native_pagination_and_exact_application_reuse_reach_collection(self):
        next_url = USI.career_url + "/?jobRecordsPerPage=1&jobOffset=1"
        client = http(USI, {
            USI.career_url: listing(total=2, next_url=next_url),
            next_url: listing(identifier="456", title="Data Engineer", total=2, offset=1),
            job().url: usi_detail(),
        })
        result = collect(USI, http=client)
        self.assertEqual((result.status, result.seen, result.eligible), ("complete", 2, 1))
        self.assertEqual(client.get.call_count, 3)
        self.assertNotIn("Company culture", result.jobs[0].description)
        self.assertEqual(result.jobs[0].posted, "2026-12-01")
        self.assertIn("Pune, India", result.jobs[0].location)

    def test_unavailable_employment_is_not_inferred_from_company_or_level(self):
        client = http(USI, {USI.career_url: listing(), job().url: usi_detail(employment="")})
        result = collect(USI, http=client)
        self.assertEqual((result.status, result.eligible), ("incomplete", 0))
        self.assertIsNone(result.jobs[0].employment)
        self.assertEqual(result.failure_kind, "source_metadata_unavailable")

    def test_nonstring_posting_dates_are_invalid_not_silently_unavailable(self):
        value = job()
        for date in (False, 0, [], {}):
            raw = usi_detail().replace('"datePosted": "2026-12-01"',
                                       '"datePosted": ' + json.dumps(date))
            with self.subTest(date=date), self.assertRaisesRegex(SourceError, "posting date"):
                verify(value, http(USI, {}), (value.url, raw))

    def test_bloomberg_exact_visible_fields_and_listing_country_are_required(self):
        value = job(BLOOMBERG)
        client = http(BLOOMBERG, {})
        self.assertTrue(verify(value, client, (value.url, bloomberg_detail())))
        self.assertEqual(value.country, "India")
        self.assertIsNone(value.posted)
        spaced = bloomberg_detail().replace('content="Software Engineer II"',
                                            'content=" Software  Engineer II "')
        self.assertTrue(verify(job(BLOOMBERG), client, (value.url, spaced)))
        for raw in (bloomberg_detail(location="London"),
                    bloomberg_detail(title="Other title"),
                    bloomberg_detail(identifier="999")):
            with self.subTest(raw=raw), self.assertRaises(SourceError):
                verify(job(BLOOMBERG), client, (value.url, raw))

    def test_missing_or_changed_pagination_never_claims_complete(self):
        next_url = USI.career_url + "/?jobRecordsPerPage=1&jobOffset=1"
        for raw in (listing(total=2), listing(total=2, next_url=next_url + "0")):
            with self.subTest(raw=raw), self.assertRaises(SourceError):
                inventory(USI, http(USI, {USI.career_url: raw}))
        rows = {USI.career_url: listing(total=2, next_url=next_url),
                next_url: listing(total=2, offset=1), job().url: usi_detail()}
        result = collect(USI, http=http(USI, rows))
        self.assertEqual((result.status, result.seen, result.eligible), ("incomplete", 1, 1))
        self.assertTrue(any("repeated identical" in error for error in result.errors))

    def test_wrong_employer_id_and_redirect_are_never_verified(self):
        client = http(USI, {})
        value = job()
        with self.assertRaises(SourceError):
            verify(value, client, (value.url, usi_detail(application="999")))
        with self.assertRaises(SourceError):
            verify(value, client, (USI.career_url, usi_detail()))
        value.job_id = "999"
        with self.assertRaises(SourceError):
            verify(value, client)
        client.get.assert_not_called()
        with self.assertRaises(SourceError):
            Http(BLOOMBERG).allowed("https://unrelated.avature.net/careers/SearchJobs")

    def test_foreign_bloomberg_country_cannot_be_promoted_from_role_description(self):
        value = job(BLOOMBERG)
        value.location = "London, United Kingdom"
        self.assertFalse(verify(value, http(BLOOMBERG, {}),
                                (value.url, bloomberg_detail(location="London"))))


if __name__ == "__main__":
    unittest.main()
