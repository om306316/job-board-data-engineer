import html
import unittest
from unittest.mock import MagicMock, Mock, patch
from urllib.parse import parse_qs

from job_tracker.models import Company, Job, canonical
from job_tracker.njoyn import inventory, verify
from job_tracker.sources import Http, SourceError, collect


ROOT = "https://cgi.njoyn.com/corp/xweb/xweb.asp"
CGI = Company("CGI", ROOT + "?CLID=21001&page=joblisting&CountryID=IN&lang=1", "njoyn")
ACTION = ROOT + "?NTKN=c&clid=21001&Page=joblisting"
DESCRIPTION = "Build production data pipelines."


def job(identifier="J1126-123", title="Data Engineer II"):
    url = canonical(ROOT + "?NTKN=c&clid=21001&Page=JobDetails&Jobid=" + identifier
                    + "&BRID=1234&lang=1")
    return Job("CGI", identifier, title, url, "Bangalore, India", "", source_kind="njoyn")


def listing(values=None, total=None, page=1, pages=1):
    values = [job()] if values is None else values
    total = len(values) if total is None else total
    rows = "".join('<tr><td><a href="' + html.escape(value.url) + '">' + value.job_id
                   + '</a></td><td>' + value.title
                   + '</td><td>Software Development</td><td>Bangalore</td><td>India</td></tr>'
                   for value in values)
    return ('<form id="filterform" method="post" action="' + html.escape(ACTION) + '">'
            '<input type="hidden" name="Inp_country" value="IN">'
            f'<input type="hidden" name="pn" value="{page}">'
            '<input type="text" name="Inp_Keywords" value="">'
            '<select id="Inp_Country_CGI" name="inp_Country_CGI" multiple>'
            '<option value="IN">India</option></select></form>'
            f'<header>Search Results ({total})</header><table class="table-result-search">'
            + rows + f'</table><p>Page {page} of {pages}</p>'
            + (f'<a href="javascript:gotopage({page + 1})">NEXT</a>' if page < pages else "")
            + '<script>function gotopage(thePage){form.pn.value = thePage;form.submit();}</script>')


def detail(value=None, employment="Full Time"):
    value = value or job()
    return ('<h1>' + value.title + '</h1><p>Main location: India, Karnataka, Bangalore</p>'
            '<p>Position ID: ' + value.job_id + '</p><p>Employment Type: ' + employment + '</p>'
            '<h2>Position Description:</h2><p>' + DESCRIPTION + '</p>'
            '<h2>Your future duties and responsibilities:</h2><p>Build APIs.</p>'
            '<h2>Required qualifications to be successful in this role:</h2>'
            '<p>3 years data engineering experience. Python.</p><h2>Skills:</h2>Java'
            '<h2>What you can expect from us:</h2>Company culture.'
            '<form id="form1" method="post" action="' + html.escape(
                ROOT + "?NTKN=c&page=login&BRID=1234&jobid=" + value.job_id)
            + '"><input type="submit" id="BTN_ApplyNow" name="BT_Apply" value="Apply Now"></form>')


def client(pages):
    http = Mock(spec=Http)
    http.company = CGI
    http.allowed.side_effect = Http(CGI).allowed
    http.get.side_effect = lambda url, **kwargs: (url, pages[url])
    return http


class NjoynTests(unittest.TestCase):
    def test_published_listing_form_only_and_cached_exact_application(self):
        second = job("J1126-456", "Data Analyst")
        http = client({CGI.career_url: listing(total=2, pages=2),
                       ACTION: listing([second], total=2, page=2, pages=2),
                       job().url: detail()})
        with patch("job_tracker.njoyn.PAGE_SIZE", 1):
            result = collect(CGI, http=http)
        self.assertEqual((result.status, result.seen, result.eligible), ("complete", 2, 1))
        self.assertEqual(http.get.call_count, 3)
        self.assertEqual(http.get.call_args_list[1].kwargs,
                         {"form": {"Inp_country": "IN", "pn": "2", "Inp_Keywords": "",
                                   "inp_Country_CGI": "IN"}})
        self.assertEqual(http.get.call_args_list[2].kwargs, {})
        self.assertIsNone(result.jobs[0].posted)
        self.assertNotIn("Company culture", result.jobs[0].description)

    def test_employer_scope_country_page_and_application_id_are_exact(self):
        for before, after in (("jobid=J1126-123", "jobid=J1126-999"),
                              ("BRID=1234", "BRID=9999"),
                              ('value="Apply Now"', 'value="Unavailable"'),
                              ("Position ID: J1126-123", "Position ID: J1126-999"),
                              ('type="submit"', 'type="button"'),
                              ('id="BTN_ApplyNow"', 'id="other"')):
            with self.subTest(after=after), self.assertRaises(SourceError):
                verify(job(), client({}), (job().url, detail().replace(before, after)))
        for before, after in (('value="IN"', 'value="US"'),
                              ('value="1"', 'value="2"'),
                              ("Search Results (1)", "Search Results unavailable")):
            with self.subTest(after=after), self.assertRaises(SourceError):
                inventory(CGI, client({CGI.career_url: listing().replace(before, after)}))
        with self.assertRaises(SourceError):
            Http(CGI).allowed(ROOT.replace("cgi.", "other."))

    def test_outside_india_search_hit_does_not_discard_later_verified_india_job(self):
        foreign = job("J1126-456")
        raw = listing([foreign, job()]).replace("<td>India</td>", "<td>Sweden</td>", 1)
        http = client({CGI.career_url: raw, job().url: detail()})
        result = collect(CGI, http=http)
        self.assertEqual((result.status, result.seen, result.eligible), ("incomplete", 2, 1))
        self.assertEqual(http.get.call_count, 2)
        self.assertTrue(any("non-India" in error for error in result.errors))

    def test_unknown_employment_remains_unknown_and_native_dates_are_not_invented(self):
        value = job()
        self.assertFalse(verify(value, client({}), (value.url, detail(employment="Permanent"))))
        self.assertEqual(value.rejection, "Full-time employment unavailable")
        value = job()
        self.assertTrue(verify(value, client({}), (value.url, detail())))
        self.assertIsNone(value.posted)
        self.assertIsNone(value.updated)

    def test_native_sections_not_broken_generic_schema_establish_role_requirements(self):
        value = job()
        raw = detail() + '<script type="application/ld+json">{"broken": invalid}</script>'
        self.assertTrue(verify(value, client({}), (value.url, raw)))
        raw = detail().replace(DESCRIPTION, DESCRIPTION + " At least 5 years experience.")
        self.assertFalse(verify(job(), client({}), (job().url, raw)))
        raw = detail().replace(
            '<h2>Required qualifications to be successful in this role:</h2>'
            '<p>3 years data engineering experience. Python.</p>', "")
        raw = raw.replace(DESCRIPTION, DESCRIPTION + " Required: 3 years data engineering experience.")
        value = job()
        self.assertTrue(verify(value, client({}), (value.url, raw)))
        self.assertEqual(value.minimum_experience, 3)

    def test_throttled_detail_does_not_retry_later_candidates_through_generic_enrichment(self):
        http = client({})
        http.get.side_effect = [
            (CGI.career_url, listing([job(), job("J1126-456")])),
            SourceError("CGI rate limit", "source_rate_limited"),
        ]
        result = collect(CGI, http=http)
        self.assertEqual((result.status, result.seen, result.eligible), ("incomplete", 2, 0))
        self.assertEqual(http.get.call_count, 2)
        self.assertTrue(all(not value.verified and value.rejection for value in result.jobs))

    def test_missing_pagination_or_short_page_preserves_incomplete_progress(self):
        for last in (listing([], total=2, page=2, pages=2),
                     listing([job("J1126-456", "Different title")], total=2, page=1, pages=2)):
            http = client({CGI.career_url: listing(total=2, pages=2), ACTION: last})
            with self.subTest(last=last), patch("job_tracker.njoyn.PAGE_SIZE", 1):
                result = collect(CGI, http=http)
                self.assertEqual((result.status, result.seen, result.eligible), ("incomplete", 1, 0))
        raw = listing(total=2, pages=2).replace("javascript:gotopage(2)", "javascript:unknown(2)")
        with patch("job_tracker.njoyn.PAGE_SIZE", 1), self.assertRaises(SourceError):
            inventory(CGI, client({CGI.career_url: raw}))

    def test_exact_duplicate_does_not_discard_verified_unique_candidates(self):
        http = client({CGI.career_url: listing(total=2, pages=2),
                       ACTION: listing(total=2, page=2, pages=2), job().url: detail()})
        with patch("job_tracker.njoyn.PAGE_SIZE", 1):
            result = collect(CGI, http=http)
        self.assertEqual((result.status, result.seen, result.eligible), ("incomplete", 1, 1))
        self.assertTrue(any("repeated identical" in e for e in result.errors))

    def test_http_form_transport_is_explicit_not_a_json_or_application_post(self):
        http = Http(CGI)
        response = MagicMock()
        response.__enter__.return_value = response
        response.url, response.read.return_value = ACTION, b"<p>Results</p>"
        http.opener.open = Mock(return_value=response)
        self.assertEqual(http.get(ACTION, form={"pn": "2", "Inp_country": "IN"})[1],
                         "<p>Results</p>")
        request = http.opener.open.call_args.args[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(parse_qs(request.data.decode()), {"pn": ["2"], "Inp_country": ["IN"]})
        self.assertEqual(request.get_header("Content-type"), "application/x-www-form-urlencoded")
        with self.assertRaises(SourceError):
            http.get(ACTION, {"json": True}, form={"pn": "2"})


if __name__ == "__main__":
    unittest.main()
