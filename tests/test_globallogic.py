import unittest
from unittest.mock import Mock, patch

from job_tracker.globallogic import ROOT, inventory, verify
from job_tracker.models import Company, Job
from job_tracker.sources import Http, SourceError, collect


COMPANY = Company("GlobalLogic", ROOT + "?location=india", "globallogic")


def job(identifier="IRC123", title="Data Engineer II"):
    return Job(COMPANY.name, identifier, title + " " + identifier,
               "https://www.globallogic.com/in/careers/data-engineer-" + identifier.lower() + "/",
               "Bangalore, India", "", source_kind="globallogic")


def page_url(number):
    return ROOT + (f"page/{number}/" if number > 1 else "") + "?location=india"


def listing(values=None, current=1, last=1, country="India"):
    values = [job()] if values is None else values
    cards = "".join(f'<a class="job_box" href="{value.url}">'
                    '<span class="job_location">Bangalore</span>'
                    f'<span class="job_location">{country}</span><h4>{value.title}</h4></a>'
                    for value in values)
    pager = "".join(f'<a class="page-numbers" href="{page_url(number)}">{number}</a>'
                    for number in {1, last} if number != current)
    return (cards + f'<span class="page-numbers current" aria-current="page">{current}</span>'
            + pager + (f'<a class="next page-numbers" href="{page_url(current + 1)}">Next</a>'
                       if current < last else ""))


def detail(value=None, employment="Full Time"):
    value = value or job()
    metadata = {"Experience": "3-5 years", "Location": "India - Bangalore",
                "Work Model": "Hybrid"}
    if employment:
        metadata["Employment Type"] = employment
    return (f'<div class="career_banner_code">{value.job_id}</div><h1>{value.title}</h1>'
            '<div class="career_banner_sub_head">Published on 1 December 2026</div>'
            + "".join(f'<div class="career_banner_details"><span>{key}</span><p>{text}</p></div>'
                      for key, text in metadata.items())
            + '<h4>Description</h4><p>Build production data pipelines.</p>'
            '<h4>Requirements</h4><p>3 years data engineering experience. Python.</p>'
            '<h4>Job responsibilities</h4><p>Implement services.</p>'
            '<h4>What we offer</h4><p>Company culture.</p>'
            '<form method="post" id="applynow-form">'
            f'<input type="hidden" name="mailIRC" value="{value.job_id}">'
            f'<input type="hidden" name="mailTitle" value="{value.url}">'
            '<input type="submit" id="applynow-arrow" value="Submit"></form>')


def client(pages):
    http = Mock(spec=Http)
    http.company = COMPANY
    http.allowed.side_effect = Http(COMPANY).allowed
    http.get.side_effect = lambda url: (url, pages[url])
    return http


class GlobalLogicTests(unittest.TestCase):
    def test_native_pagination_and_exact_cached_application_preserve_title_rules(self):
        second = job("IRC456", "Data Analyst")
        http = client({page_url(1): listing(last=2),
                       page_url(2): listing([second], current=2, last=2),
                       job().url: detail()})
        with patch("job_tracker.globallogic.PAGE_SIZE", 1):
            result = collect(COMPANY, http=http)
        self.assertEqual((result.status, result.seen, result.eligible), ("complete", 2, 1))
        self.assertEqual(http.get.call_count, 3)
        value = result.jobs[0]
        self.assertEqual((value.minimum_experience, value.posted, value.arrangement),
                         (3, "2026-12-01", "Hybrid"))
        self.assertIsNone(value.updated)
        self.assertNotIn("Company culture", value.description)

    def test_unknown_employment_is_not_inferred_from_an_open_application(self):
        http = client({page_url(1): listing(), job().url: detail(employment=None)})
        result = collect(COMPANY, http=http)
        self.assertEqual((result.status, result.eligible), ("incomplete", 0))
        self.assertEqual(result.failure_kind, "source_metadata_unavailable")
        self.assertIsNone(result.jobs[0].employment)
        self.assertFalse(verify(job(), client({}), (job().url, detail(employment="Permanent"))))

    def test_exact_individual_locations_from_native_elements_not_blind_comma_splitting(self):
        separate = detail().replace("<p>India - Bangalore</p>",
                                    "<p>Bengaluru, India</p><p><strong>Pune</strong>, India</p>")
        result = collect(COMPANY, http=client({page_url(1): listing(), job().url: separate}))
        self.assertEqual(result.jobs[0].location, "Bengaluru, India; Pune, India")
        listing_only = client({})
        listing_only.get.side_effect = [(page_url(1), listing(country="Pune, India")
                                         .replace(">Bangalore<", ">Bengaluru, India<")), SourceError("Offline")]
        self.assertEqual(inventory(COMPANY, listing_only)[0][0].location, "Bengaluru, India; Pune, India")

    def test_exact_native_title_requisition_and_enabled_form_are_required(self):
        for before, after in (
                ('name="mailIRC" value="IRC123"', 'name="mailIRC" value="IRC999"'),
                ('name="mailTitle" value="' + job().url, 'name="mailTitle" value="' + job("IRC456").url),
                ('id="applynow-arrow"', 'id="applynow-arrow" disabled'),
                ('id="applynow-arrow"', 'id="applynow-arrow" aria-disabled="true"'),
                ('<h1>' + job().title, '<h1>Different title'),
                ("Published on 1 December 2026", "Publication date unavailable")):
            with self.subTest(after=after), self.assertRaises(SourceError):
                verify(job(), client({}), (job().url, detail().replace(before, after)))
        foreign = detail().replace("India - Bangalore", "United Kingdom - London")
        self.assertFalse(verify(job(), client({}), (job().url, foreign)))

    def test_noncontiguous_or_truncated_pagination_is_not_complete(self):
        first = listing(last=2)
        cases = (first.replace('class="next page-numbers"', 'class="other"'),
                 first.replace('class="next page-numbers" href="' + page_url(2),
                               'class="next page-numbers" href="' + page_url(3)),
                 first.replace('?location=india', '?location=united-states'))
        for raw in cases:
            with self.subTest(raw=raw), patch("job_tracker.globallogic.PAGE_SIZE", 1):
                result = collect(COMPANY, http=client({page_url(1): raw}))
                self.assertNotEqual(result.status, "complete")
                self.assertEqual(result.eligible, 0)
        with self.assertRaises(SourceError):
            inventory(COMPANY, client({page_url(1): listing([], last=2)}))

    def test_duplicate_native_identity_does_not_discard_verified_unique_candidate(self):
        http = client({page_url(1): listing(last=2),
                       page_url(2): listing(current=2, last=2), job().url: detail()})
        with patch("job_tracker.globallogic.PAGE_SIZE", 1):
            result = collect(COMPANY, http=http)
        self.assertEqual((result.status, result.seen, result.eligible), ("incomplete", 1, 1))
        self.assertTrue(any("repeated identical" in message for message in result.errors))

    def test_foreign_search_hit_is_explicitly_incomplete_not_an_india_vacancy(self):
        second = job("IRC456")
        raw = listing().replace("India</span>", "United States</span>") + listing([second])
        raw = raw.replace('<span class="page-numbers current" aria-current="page">1</span>', "", 1)
        foreign = detail().replace("India - Bangalore", "United Kingdom - London")
        result = collect(COMPANY, http=client({
            page_url(1): raw, job().url: foreign, second.url: detail(second)}))
        self.assertEqual((result.status, result.seen, result.eligible), ("incomplete", 2, 1))
        self.assertTrue(any("non-India" in message for message in result.errors))

    def test_listing_country_gaps_do_not_omit_candidates_with_verified_india_details(self):
        raw = listing().replace('<span class="job_location">India</span>', "")
        result = collect(COMPANY, http=client({page_url(1): raw, job().url: detail()}))
        self.assertEqual((result.status, result.seen, result.eligible), ("complete", 1, 1))

    def test_throttled_detail_does_not_attempt_unverified_later_candidates(self):
        http = client({})
        http.get.side_effect = [
            (page_url(1), listing([job(), job("IRC456")])),
            SourceError("GlobalLogic rate limit", "source_rate_limited"),
        ]
        result = collect(COMPANY, http=http)
        self.assertEqual((result.status, result.seen, result.eligible), ("incomplete", 2, 0))
        self.assertEqual(http.get.call_count, 2)


if __name__ == "__main__":
    unittest.main()
