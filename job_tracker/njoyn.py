"""CGI's employer-linked India search and native, read-only Njoyn application checks."""
import math
import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlsplit

from .eligibility import OTHER_LEVEL, potential_role, without_preferred
from .models import Job, canonical, text
from .sources import Page, SourceError, admissible, still_open


HOST = "cgi.njoyn.com"
PAGE_SIZE = 50
MAX_RECORDS = 5000


class _Content(Page):
    def handle_endtag(self, tag):
        # The native requisition/form is authoritative; unrelated JSON-LD is often malformed.
        if tag == "script":
            self.script_type = None
        super().handle_endtag(tag)


class NjoynPage(HTMLParser):
    def __init__(self, raw):
        super().__init__(convert_charrefs=True)
        self.forms, self.rows = {}, []
        self.form, self.table, self.row, self.cell = None, False, None, None
        self.feed(raw)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form":
            key = attrs.get("id")
            if key in ("filterform", "form1"):
                if key in self.forms:
                    raise SourceError("Ambiguous CGI native form")
                self.form = {"attrs": attrs, "fields": {}, "inputs": [], "selects": {}}
                self.forms[key] = self.form
        if tag == "select" and self.form is not None and attrs.get("id"):
            self.form["selects"][attrs["id"]] = attrs.get("name")
        if tag == "input" and self.form is not None:
            self.form["inputs"].append(attrs)
            if attrs.get("type", "text").casefold() in ("hidden", "text") and attrs.get("name"):
                key, value = attrs["name"], attrs.get("value", "")
                fields = self.form["fields"]
                if key in fields and fields[key] != value:
                    raise SourceError("Conflicting CGI public search fields")
                fields[key] = value
        if tag == "table" and "table-result-search" in attrs.get("class", "").split():
            if self.table:
                raise SourceError("Ambiguous CGI listing table")
            self.table = True
        if self.table and tag == "tr":
            self.row = {"cells": [], "links": []}
        if self.row is not None and tag == "td":
            self.cell = []
        if self.cell is not None and tag == "a":
            self.row["links"].append(attrs.get("href", ""))

    def handle_data(self, value):
        if self.cell is not None:
            self.cell.append(value)

    def handle_endtag(self, tag):
        if tag == "form":
            self.form = None
        if tag == "td" and self.cell is not None:
            self.row["cells"].append(" ".join(" ".join(self.cell).split()))
            self.cell = None
        if tag == "tr" and self.row is not None:
            if self.row["cells"]:
                self.rows.append(self.row)
            self.row = None
        if tag == "table":
            self.table = False


def _query(url, page, identifier=None, *, application=False):
    parts = urlsplit(canonical(url))
    values = parse_qs(parts.query, keep_blank_values=True)
    query = {key.casefold(): value for key, value in values.items()}
    if (parts.hostname != HOST or parts.path.lower() != "/corp/xweb/xweb.asp"
            or len(query) != len(values)
            or [value.casefold() for value in query.get("page", [])] != [page.casefold()]
            or query.get("clid") != ["21001"] and not (
                application and "clid" not in query)
            or identifier is not None and query.get("jobid") != [identifier]):
        raise SourceError("CGI native employer/page/requisition scope changed")
    return query


def _scope(company):
    if company.name != "CGI":
        raise SourceError("Unverified Njoyn employer")
    query = _query(company.career_url, "joblisting")
    if query.get("countryid") != ["IN"] or query.get("lang") != ["1"]:
        raise SourceError("CGI India/English query changed")


def _notice(http, message, kind="incomplete_enumeration"):
    http.discovery_failure_kind = kind
    if message not in http.discovery_errors:
        http.discovery_errors.append(message)


def _detail(job, http, cached_page=None):
    _scope(http.company)
    if (job.company != http.company.name or job.source_kind != "njoyn"
            or not re.fullmatch(r"J\d{4}-\d+", job.job_id)):
        raise SourceError("CGI exact native requisition identity unavailable")
    query = _query(job.url, "JobDetails", job.job_id)
    final, raw = cached_page if cached_page is not None else http.get(job.url)
    http.allowed(final)
    if canonical(final) != job.url:
        raise SourceError("CGI detail redirected away from its exact requisition")
    page, parsed, visible = _Content(raw), NjoynPage(raw), text(raw)
    form = parsed.forms.get("form1")
    if not form or form["attrs"].get("method", "").casefold() != "post":
        raise SourceError("CGI native application form unavailable", "application_verification_error")
    target = urljoin(final, form["attrs"].get("action", ""))
    application = _query(target, "login", job.job_id, application=True)
    if application.get("brid") != query.get("brid") or not query.get("brid"):
        raise SourceError("CGI exact application branch/requisition mismatch")
    enabled = any(value.get("id") == "BTN_ApplyNow"
                  and value.get("type", "").casefold() == "submit"
                  and value.get("value") == "Apply Now" and "disabled" not in value
                  for value in form["inputs"])
    if (not enabled or job.title not in page.headings or not re.search(
            r"\bPosition ID:\s*" + re.escape(job.job_id) + r"\b", visible)
            or not still_open(raw)):
        raise SourceError("CGI live exact title/requisition/application unavailable",
                          "application_verification_error")
    description = page.sections.get("Position Description:", "")
    required = page.sections.get("Required qualifications to be successful in this role:", "")
    if not description:
        raise SourceError("CGI primary role description unavailable", "source_metadata_unavailable")
    location = re.search(r"\bMain location:\s*(.*?)\s*Position ID:", visible)
    employment = re.search(r"\bEmployment Type:\s*(.*?)\s*Position Description:", visible)
    if not location or not location[1]:
        raise SourceError("CGI native location unavailable", "source_metadata_unavailable")
    job.location = location[1]
    job.country = None
    job.employment = employment[1] if employment else None
    job.description = " ".join(filter(None, (
        description, page.sections.get("Your future duties and responsibilities:"), required,
        page.sections.get("Skills:"))))
    job.required_qualifications = " ".join(
        without_preferred(section) for section in (
            description, page.sections.get("Your future duties and responsibilities:"), required)
        if section)
    # Its JSON-LD identifies client 21001, not this requisition; no native posting date is verified.
    job.posted, job.updated = None, None
    return final, raw


def verify(job, http, cached_page=None):
    _detail(job, http, cached_page)
    return bool(admissible(job))


def inventory(company, http):
    _scope(company)
    jobs, seen, offset, total, page_number = [], {}, 0, None, 1
    http.partial_jobs, http.discovery_errors, http.application_cache = jobs, [], {}
    http.progress_source, http.seen_count = company.career_url, 0
    url, form_fields = company.career_url, None
    while total is None or offset < total:
        final, raw = http.get(url) if form_fields is None else http.get(url, form=form_fields)
        http.allowed(final)
        if canonical(final) != canonical(url):
            raise SourceError("CGI public search redirected")
        page, parsed, visible = _Content(raw), NjoynPage(raw), text(raw)
        counts = {int(value.replace(",", "")) for value in re.findall(
            r"\bSearch Results\s*\(([\d,]+)\)", visible)}
        pagers = {tuple(map(int, row)) for row in re.findall(r"\bPage\s+(\d+)\s+of\s+(\d+)", visible)}
        if len(counts) != 1 or len(pagers) != 1:
            raise SourceError("CGI explicit inventory total/page range unavailable")
        count = counts.pop()
        expected_page = (page_number, max(1, math.ceil(count / PAGE_SIZE)))
        if (not 0 <= count <= MAX_RECORDS or pagers.pop() != expected_page
                or len(parsed.rows) != min(PAGE_SIZE, max(0, count - offset))):
            raise SourceError("CGI inventory total/page size unavailable or truncated")
        form = parsed.forms.get("filterform")
        if not form or form["attrs"].get("method", "").casefold() != "post":
            raise SourceError("CGI published listing pagination form unavailable")
        action = urljoin(final, form["attrs"].get("action", ""))
        _query(action, "joblisting")
        fields = form["fields"]
        country_control = form["selects"].get("Inp_Country_CGI")
        if (fields.get("Inp_country") != "IN" or fields.get("pn") != str(page_number)
                or country_control != "inp_Country_CGI"):
            raise SourceError("CGI India/native page query was not preserved")
        if total is not None and total != count:
            _notice(http, "CGI live inventory total changed during pagination")
        total = count
        for row in parsed.rows:
            cells = row["cells"]
            if len(cells) != 5 or len(row["links"]) != 1:
                raise SourceError("CGI native listing row contract changed")
            identifier, title, _, city, country = cells
            if not re.fullmatch(r"J\d{4}-\d+", identifier) or not title or not city:
                raise SourceError("CGI native identity/location unavailable")
            target = canonical(urljoin(final, row["links"][0]))
            _query(target, "JobDetails", identifier)
            identity = (title, target)
            if identifier in seen:
                if seen[identifier] != identity:
                    raise SourceError("Conflicting CGI native requisition identity")
                _notice(http, "CGI repeated identical requisition during pagination")
                continue
            seen[identifier] = identity
            http.seen_count = len(seen)
            if country != "India":
                _notice(http, "CGI India query included a non-India/unknown-country listing: "
                        + identifier, "source_record_unavailable")
                continue
            if potential_role(title) and not OTHER_LEVEL.search(title):
                jobs.append(Job(company.name, identifier, title, target,
                                city + ", India", "", source_kind="njoyn",
                                rejection="Official CGI detail/application verification unavailable"))
        offset += len(parsed.rows)
        if offset >= total:
            break
        if ("javascript:gotopage(" + str(page_number + 1) + ")") not in page.links or not re.search(
                r"form\.pn\.value\s*=\s*thePage\s*;", raw):
            raise SourceError("CGI published next-page form behavior unavailable")
        page_number += 1
        url, form_fields = action, dict(fields, pn=str(page_number), inp_Country_CGI="IN")
    http.enumerated = len(seen)
    if len(seen) != total:
        _notice(http, "CGI unique count does not equal the last reported total")
    for job in jobs:
        try:
            http.application_cache[job.job_id] = _detail(job, http)
            if admissible(job):
                job.rejection = None
            elif job.rejection == "Full-time employment unavailable":
                _notice(http, job.rejection + ": " + job.url, "source_metadata_unavailable")
        except SourceError as exc:
            job.rejection = "Official CGI detail/application verification unavailable"
            _notice(http, str(exc) + ": " + job.url, exc.kind)
            if exc.kind in ("source_rate_limited", "portal_unavailable"):
                break
    return jobs, company.career_url
