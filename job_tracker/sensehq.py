"""Published LTTS India SenseHQ pages, totals and requisition-bound application UI."""
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit

from .eligibility import OTHER_LEVEL, potential_role, without_preferred
from .models import Job, canonical, text
from .sources import Page, SourceError, admissible, still_open


HOST = "ltts.sensehq.com"
SEARCH = "https://" + HOST + "/careers/jobs"
PAGE_SIZE = 10
MAX_RECORDS = 5000


class _VisibleFields(HTMLParser):
    def __init__(self, raw):
        super().__init__(convert_charrefs=True)
        self.paragraphs, self.buttons, self.parts = [], [], []
        self.tag = None
        self.enabled = True
        self.feed(raw)

    def handle_starttag(self, tag, attrs):
        if tag in ("p", "button"):
            self.tag, self.parts = tag, []
            attrs = dict(attrs)
            self.enabled = (tag != "button" or "disabled" not in attrs
                            and (attrs.get("aria-disabled") or "").casefold() != "true")

    def handle_data(self, value):
        if self.tag:
            self.parts.append(value)

    def handle_endtag(self, tag):
        if self.tag == tag:
            value = " ".join(" ".join(self.parts).split())
            if self.enabled:
                (self.buttons if tag == "button" else self.paragraphs).append(value)
            self.tag = None


def _scope(company):
    parts = urlsplit(canonical(company.career_url))
    if (company.name != "LTTS" or parts.hostname != HOST or parts.path != "/careers/jobs"
            or parse_qs(parts.query, keep_blank_values=True) != {
                "page": ["0"], "department": ["LTTS India"], "maxExp": ["100"]}):
        raise SourceError("Unverified SenseHQ employer/department configuration")


def _props(raw, route):
    pages = [value for value in Page(raw).json_scripts
             if isinstance(value, dict) and value.get("page") == route]
    if len(pages) != 1 or pages[0].get("isFallback") is not False:
        raise SourceError("SenseHQ native page payload unavailable or fallback")
    data = pages[0]
    props, query = data.get("props", {}).get("pageProps"), data.get("query")
    if not isinstance(props, dict) or not isinstance(query, dict):
        raise SourceError("SenseHQ native props/query unavailable")
    organization = props.get("organization", {})
    if (not isinstance(organization, dict) or organization.get("id") != 5058
            or organization.get("name") != "LTTS" or organization.get("subdomain") != "ltts"
            or props.get("preview") is not False):
        raise SourceError("SenseHQ employer identity/publication scope changed")
    return props, query


def _record(row):
    if (not isinstance(row, dict) or type(row.get("id")) is not int or row["id"] <= 0
            or row.get("organization_id") != 5058 or row.get("department") != "LTTS India"
            or row.get("job_status") != "OPEN"):
        raise SourceError("SenseHQ record employer/department/active identity mismatch")
    for field in ("title", "location"):
        if not isinstance(row.get(field), str) or not row[field].strip():
            raise SourceError("SenseHQ required field unavailable: " + field)
    code = row.get("code")
    if code is not None and (not isinstance(code, str) or code and not re.fullmatch(r"\d+", code)):
        raise SourceError("SenseHQ native requisition code unavailable")
    if row.get("job_type") is not None and not isinstance(row["job_type"], str):
        raise SourceError("SenseHQ employment metadata malformed")
    return str(row["id"]), text(row["title"]), code or None


def _notice(http, message, kind="incomplete_enumeration"):
    http.discovery_failure_kind = kind
    if message not in http.discovery_errors:
        http.discovery_errors.append(message)


def _detail(job, http, cached_page=None):
    _scope(http.company)
    if (job.company != http.company.name or job.source_kind != "sensehq"
            or not re.fullmatch(r"[1-9]\d*", job.job_id)
            or job.url != SEARCH + "/" + job.job_id):
        raise SourceError("SenseHQ off-employer or invalid native posting URL")
    final, raw = cached_page if cached_page is not None else http.get(job.url)
    http.allowed(final)
    if canonical(final) != job.url:
        raise SourceError("SenseHQ detail redirected away from its exact posting")
    props, query = _props(raw, "/job")
    row = props.get("job")
    identifier, title, _ = _record(row)
    if (query.get("id") != job.job_id or identifier != job.job_id or title != job.title
            or row.get("is_active") is not True or row.get("is_deleted") is not False
            or row.get("is_published") is not True):
        raise SourceError("SenseHQ exact public active detail identity unavailable",
                          "application_verification_error")
    fields = _VisibleFields(raw)
    if (job.title not in fields.paragraphs or row["location"] not in text(raw)
            or "Apply Now" not in fields.buttons or not still_open(raw)):
        raise SourceError("SenseHQ exact visible title/location/application UI unavailable",
                          "application_verification_error")
    office = row.get("office") if row.get("office") is not None else {}
    if not isinstance(office, dict):
        raise SourceError("SenseHQ job office unavailable")
    country = office.get("country")
    if country is not None and not isinstance(country, str):
        raise SourceError("SenseHQ country metadata malformed")
    job.location, job.country = row["location"], country or None
    job.employment = row.get("job_type") or None
    description = row.get("description_external")
    if not isinstance(description, str) or not text(description):
        raise SourceError("SenseHQ required role description unavailable", "source_metadata_unavailable")
    job.description = text(description)
    skills = row.get("skills_and_expertise_external")
    if skills is not None and not isinstance(skills, str):
        raise SourceError("SenseHQ required skills metadata malformed")
    job.required_qualifications = without_preferred(job.description + " " + text(skills or ""))
    minimum, maximum = row.get("experience_start"), row.get("experience_end")
    if (any(value is not None and (type(value) is not int or not 0 <= value <= 60)
            for value in (minimum, maximum))
            or minimum is not None and maximum is not None and minimum > maximum):
        raise SourceError("SenseHQ experience metadata malformed")
    # Both zero is this portal's unset range, not a stated zero-year requirement.
    if minimum is not None and (minimum or maximum):
        experience = "{}-{}".format(minimum, maximum) if maximum is not None else str(minimum)
        job.required_qualifications += " Required experience: " + experience + " years."
    updated = row.get("updated_on")
    if updated is not None and (type(updated) is not int or updated <= 0):
        raise SourceError("SenseHQ update timestamp unavailable")
    try:
        job.updated = (datetime.fromtimestamp(updated / 1000, timezone.utc).isoformat()
                       if updated is not None else None)
    except (ValueError, OverflowError, OSError) as exc:
        raise SourceError("SenseHQ invalid update timestamp") from exc
    job.posted = None
    arrangement = row.get("workplace_type")
    if arrangement is not None and not isinstance(arrangement, str):
        raise SourceError("SenseHQ work arrangement metadata malformed")
    job.arrangement = arrangement or None
    return final, raw


def verify(job, http, cached_page=None):
    _detail(job, http, cached_page)
    return bool(admissible(job))


def inventory(company, http):
    _scope(company)
    jobs, seen, offset, total, page = [], {}, 0, None, 0
    http.partial_jobs, http.discovery_errors, http.application_cache = jobs, [], {}
    http.progress_source, http.seen_count = company.career_url, 0
    while total is None or offset < total:
        parts = urlsplit(company.career_url)
        query = {"page": str(page), "department": "LTTS India", "maxExp": "100"}
        url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))
        final, raw = http.get(url)
        http.allowed(final)
        if canonical(final) != canonical(url):
            raise SourceError("SenseHQ inventory redirected away from its scoped query")
        props, echoed = _props(raw, "/jobs")
        if echoed != query:
            raise SourceError("SenseHQ page/department/experience query was not preserved")
        data = props.get("jobsData")
        if not isinstance(data, dict):
            raise SourceError("SenseHQ jobs/count payload unavailable")
        count, rows = data.get("count"), data.get("rows")
        if (type(count) is not int or not 0 <= count <= MAX_RECORDS
                or not isinstance(rows, list)
                or len(rows) != min(PAGE_SIZE, max(0, count - offset))):
            raise SourceError("SenseHQ total/page-size contract unavailable or truncated")
        if total is not None and total != count:
            _notice(http, "SenseHQ live inventory total changed during pagination")
        total = count
        for row in rows:
            identifier, title, code = _record(row)
            identity = (title, code)
            if identifier in seen:
                if seen[identifier] != identity:
                    raise SourceError("Conflicting SenseHQ native posting identity")
                _notice(http, "SenseHQ repeated identical posting during pagination")
                continue
            seen[identifier] = identity
            http.seen_count = len(seen)
            if potential_role(title) and not OTHER_LEVEL.search(title):
                jobs.append(Job(company.name, identifier, title, SEARCH + "/" + identifier,
                                row["location"], "", source_kind="sensehq",
                                rejection="Official SenseHQ detail/application verification unavailable"))
        offset += len(rows)
        page += 1
    http.enumerated = len(seen)
    if len(seen) != total:
        _notice(http, "SenseHQ unique count does not equal the last reported total")
    for job in jobs:
        try:
            http.application_cache[job.job_id] = _detail(job, http)
            if admissible(job):
                job.rejection = None
            elif job.rejection == "Full-time employment unavailable":
                _notice(http, job.rejection + ": " + job.url, "source_metadata_unavailable")
        except SourceError as exc:
            job.rejection = "Official SenseHQ detail/application verification unavailable"
            _notice(http, str(exc) + ": " + job.url, exc.kind)
            if exc.kind in ("source_rate_limited", "portal_unavailable"):
                break
    return jobs, company.career_url
