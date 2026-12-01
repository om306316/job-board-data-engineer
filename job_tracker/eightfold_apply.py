"""Verified public Eightfold apply-v2 contract, distinct from pcsx.

Wire collect_inventory into source dispatch and verify into application dispatch
for source_kind ``eightfold_apply``. That company kind must share Http's existing
global Eightfold pacing. Only HSBC has verified this contract; pcsx landing pages
are not evidence that another tenant supports apply-v2.
"""
import json
import re
from html.parser import HTMLParser
from urllib.parse import parse_qs, urlencode, urlsplit

from .eligibility import OTHER_LEVEL, potential_role, without_preferred
from .models import Company, Job, canonical, text
from .sources import Page, SourceError, admissible, expired, job_postings, still_open


VERIFIED_COMPANIES = (
    Company("HSBC", "https://portal.careers.hsbc.com/careers?location=India",
            "eightfold_apply", "hsbc.com"),
)
_APPLICATION_TENANTS = {"HSBC": ("career2.successfactors.eu", "hsbcholdin")}
PAGE_SIZE = 10
MAX_TOTAL = 10000


class _Bootstrap(HTMLParser):
    def __init__(self, raw):
        super().__init__()
        self.active, self.parts, self.values = False, [], []
        self.feed(raw)

    def handle_starttag(self, tag, attrs):
        if tag == "code" and dict(attrs).get("id") == "smartApplyData":
            self.active, self.parts = True, []

    def handle_data(self, data):
        if self.active:
            self.parts.append(data)

    def handle_endtag(self, tag):
        if tag == "code" and self.active:
            self.values.append(json.loads("".join(self.parts)))
            self.active = False


def _bootstrap(raw, domain):
    values = _Bootstrap(raw).values
    if len(values) != 1 or not isinstance(values[0], dict) or values[0].get("domain") != domain:
        raise SourceError("Eightfold apply-v2 employer bootstrap missing or changed")
    return values[0]


def _config(company):
    verified = next((c for c in VERIFIED_COMPANIES if c.name == company.name), None)
    if (verified is None or company.board != verified.board
            or canonical(company.career_url) != canonical(verified.career_url)):
        raise SourceError("Unverified Eightfold apply-v2 company/tenant configuration")
    return "https://" + urlsplit(verified.career_url).netloc, verified.board


def _endpoint(base, domain, suffix="", **params):
    return base + "/api/apply/v2/jobs" + suffix + "?" + urlencode({"domain": domain, **params})


def _position_url(value, base, domain, pid, *, slug=False):
    parts = urlsplit(canonical(value))
    expected = "/careers/job/" + pid
    valid_path = (bool(re.fullmatch(re.escape(expected) + r"(?:-[A-Za-z0-9-]+)?", parts.path))
                  if slug else parts.path == expected)
    if (parts.netloc != urlsplit(base).netloc or not valid_path
            or parse_qs(parts.query, keep_blank_values=True) not in ({}, {"domain": [domain]})):
        raise SourceError("Eightfold off-employer or mismatched position URL")
    return canonical(value)


def _identity(row, base, domain):
    if not isinstance(row, dict) or type(row.get("id")) is not int or row["id"] <= 0:
        raise SourceError("Eightfold missing or invalid position ID")
    pid = str(row["id"])
    identifier = row.get("display_job_id")
    if (not isinstance(identifier, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", identifier)
            or row.get("ats_job_id") != identifier
            or not isinstance(row.get("name"), str) or not text(row["name"])
            or row.get("isPrivate") is not False):
        raise SourceError("Eightfold missing public requisition identity/title")
    url = _position_url(row.get("canonicalPositionUrl", ""), base, domain, pid)
    locations = row.get("locations")
    if (not isinstance(locations, list) or not locations
            or any(not isinstance(p, str) or not p.strip() for p in locations)
            or not any(re.search(r"(?:^|,\s*)(?:India|IN)\s*$", p, re.I) for p in locations)
            or row.get("location") not in locations):
        raise SourceError("Eightfold India filter returned an unverified/outside-India location")
    return pid, identifier, text(row["name"]), url


def _page(data, domain, offset):
    if not isinstance(data, dict):
        raise SourceError("Eightfold apply-v2 inventory is not an object")
    count, query = data.get("count"), data.get("query")
    if type(count) is not int or not 0 <= count <= MAX_TOTAL:
        raise SourceError("Eightfold missing or invalid inventory total")
    if (data.get("domain") != domain or data.get("location_used") != "India"
            or data.get("fuzzyResultsReturned") is not False
            or not isinstance(query, dict) or query.get("location") != "India"
            or any(value not in (None, "", []) for key, value in query.items() if key != "location")):
        raise SourceError("Eightfold employer/India/unfiltered query contract changed")
    rows = data.get("positions")
    if not isinstance(rows, list) or len(rows) != min(PAGE_SIZE, max(0, count - offset)):
        raise SourceError("Eightfold pagination truncated or returned an unexpected page size")
    return count, rows


def _values(detail, field):
    custom = detail.get("custom_JD", {})
    if not isinstance(custom, dict) or custom.get("enable") is not True:
        return []
    fields = custom.get("data_fields")
    if not isinstance(fields, dict):
        raise SourceError("Eightfold custom detail metadata changed")
    values = fields.get(field, [])
    if not isinstance(values, list) or any(not isinstance(v, str) for v in values):
        raise SourceError("Eightfold custom detail field changed: " + field)
    return list(dict.fromkeys(text(v) for v in values if text(v)))


def _incomplete(http, message, kind="incomplete_enumeration"):
    http.discovery_failure_kind = kind
    if message not in http.discovery_errors:
        http.discovery_errors.append(message)


def _missing(http, job, message, kind="source_metadata_unavailable"):
    job.rejection = message
    _incomplete(http, message + ": " + job.url, kind)


def _hydrate(company, http, job, expected, base, domain, cached_page=None):
    detail = http.json(job.verification_url)
    identity = _identity(detail, base, domain)
    if identity != expected:
        raise SourceError("Eightfold listed/detail identity changed")
    pid = identity[0]
    final, raw = cached_page or http.get(job.url)
    if canonical(final) != canonical(job.url):
        raise SourceError("Eightfold application redirected away from its published URL")
    boot = _bootstrap(raw, domain)
    positions = boot.get("positions")
    if (str(boot.get("pid")) != pid or boot.get("singleview") is not True
            or boot.get("isFallback") is not False
            or not isinstance(positions, list) or len(positions) != 1
            or _identity(positions[0], base, domain) != identity):
        raise SourceError("Eightfold detail page is a shell/fallback or has mismatched identity")
    postings = [p for script in Page(raw).scripts for p in job_postings(script)]
    if len(postings) != 1:
        raise SourceError("Eightfold exact employer JobPosting unavailable")
    posting = postings[0]
    organization = posting.get("hiringOrganization", {})
    same_as = organization.get("sameAs", "") if isinstance(organization, dict) else ""
    if (not isinstance(organization, dict) or organization.get("name") != company.name
            or same_as not in (domain, "https://" + domain, "https://" + domain + "/")
            or text(posting.get("title", "")) != job.title):
        raise SourceError("Eightfold JobPosting employer/title mismatch")
    _position_url(posting.get("url", ""), base, domain, pid, slug=True)
    address = posting.get("jobLocation", {})
    address = address.get("address", {}) if isinstance(address, dict) else {}
    country = address.get("addressCountry") if isinstance(address, dict) else None
    country = country.get("name") if isinstance(country, dict) else country
    if country is not None and country not in ("IN", "IND", "India"):
        raise SourceError("Eightfold JobPosting country is outside India")
    employment = _values(detail, "jobType")
    schema_type = posting.get("employmentType")
    if isinstance(schema_type, list):
        if any(not isinstance(v, str) for v in schema_type):
            raise SourceError("Eightfold invalid structured employment metadata")
        schema_type = "; ".join(schema_type) or None
    if schema_type is not None and not isinstance(schema_type, str):
        raise SourceError("Eightfold invalid structured employment metadata")
    stated = "; ".join(employment) or None
    if stated and schema_type and re.sub(r"[\s_-]", "", stated).lower() != re.sub(
            r"[\s_-]", "", schema_type).lower():
        raise SourceError("Eightfold contradictory employment metadata")
    description = detail.get("job_description")
    if not isinstance(description, str):
        raise SourceError("Eightfold detail description contract changed")
    job.description = text(description)
    job.required_qualifications = without_preferred(job.description) if job.description else None
    job.employment, job.country = stated or schema_type or None, country
    job.location = "; ".join(detail["locations"])
    job.arrangement = "; ".join(_values(detail, "workStyle")) or None
    job.posted = posting.get("datePosted") or None
    job.updated = None
    job.level = None
    # The insights endpoint contains inferred seniority/experience, not requirements.
    deadline = posting.get("validThrough")
    accepting = still_open(raw) and (not deadline or not expired(deadline))
    target = detail.get("apply_redirect_url")
    if not isinstance(target, str):
        accepting = False
    else:
        target_parts = urlsplit(canonical(target))
        target_query = parse_qs(target_parts.query, keep_blank_values=True)
        target_host, target_company = _APPLICATION_TENANTS[company.name]
        if (target_parts.netloc != target_host or target_parts.path != "/careers"
                or target_query.get("company") != [target_company]
                or target_query.get("career_ns") != ["job_application"]
                or target_query.get("career_job_req_id") != [job.job_id]):
            raise SourceError("Eightfold unverified employer-published application redirect")
    return accepting


def collect_inventory(company, http):
    """Enumerate the complete published India query; hydrate candidate roles only.

    SourceError preserves progress on http. discovery_errors means enumeration
    finished but required metadata did not; callers must not call that complete.
    """
    base, domain = _config(company)
    source = _endpoint(base, domain, location="India")
    jobs, seen, requisitions, offset, total = [], {}, set(), 0, None
    http.partial_jobs, http.progress_source, http.seen_count = jobs, source, 0
    http.discovery_errors, http.application_cache = [], {}
    final, raw = http.get(company.career_url)
    if canonical(final) != canonical(company.career_url):
        raise SourceError("Eightfold employer inventory landing changed")
    _bootstrap(raw, domain)
    while total is None or offset < total:
        data = http.json(_endpoint(base, domain, location="India", start=offset, num=PAGE_SIZE))
        count, rows = _page(data, domain, offset)
        if total is not None and count != total:
            _incomplete(http, "Eightfold live inventory total changed during pagination")
        total = count
        for row in rows:
            identity = _identity(row, base, domain)
            pid, identifier, title, url = identity
            if pid in seen and seen[pid] == identity:
                _incomplete(http, "Eightfold repeated identical position during pagination")
                continue
            if pid in seen or identifier in requisitions:
                raise SourceError("Eightfold duplicate position/requisition ID across pagination")
            seen[pid] = identity
            requisitions.add(identifier)
            http.seen_count = len(seen)
            if not potential_role(title) or OTHER_LEVEL.search(title):
                continue
            job = Job(company.name, identifier, title, url, "; ".join(row["locations"]), "",
                      source_kind="eightfold_apply",
                      verification_url=_endpoint(base, domain, "/" + pid))
            jobs.append(job)
            accepting = _hydrate(company, http, job, identity, base, domain)
            if not accepting:
                _missing(http, job, "Live application acceptance unverified",
                         "application_verification_error")
            elif not job.description or not job.country:
                _missing(http, job, "Required description/country metadata unavailable")
            else:
                candidate = admissible(job)
                if not candidate and job.rejection == "Full-time employment unavailable":
                    _missing(http, job, job.rejection)
                elif candidate and job.tier == "needs_review":
                    if job.minimum_experience is None:
                        _incomplete(http, "Required experience/level metadata unavailable: " + job.url,
                                    "source_metadata_unavailable")
                    # The collector skips rejections before running live verification.
                    if job.rejection in (
                            "Needs review: banking/trading rank has no explicit SDE2-equivalent mapping",
                            "Needs review: stated required experience unavailable"):
                        job.rejection = None
        offset += len(rows)
    if len(seen) != total or offset != total:
        _incomplete(http, "Eightfold unique inventory count does not equal the last reported total")
    http.enumerated = len(seen)
    return jobs, source


def verify(job, http, cached_page=None):
    """Fresh identity/metadata plus the frontend's explicit read-only open check.

    No login, application creation or ATS navigation is needed. The official job
    page publishes its requisition-bound ATS target; jobs/open is the frontend's
    acceptance gate. Never treat HTTP 200 or an empty application shell as open.
    """
    base, domain = _config(http.company)
    parts = urlsplit(job.verification_url or "")
    match = re.fullmatch(r"/api/apply/v2/jobs/([1-9][0-9]*)", parts.path)
    if (job.source_kind != "eightfold_apply" or job.company != http.company.name
            or not match or parts.netloc != urlsplit(base).netloc
            or canonical(job.verification_url) != canonical(_endpoint(base, domain, "/" + match[1]))):
        return False
    expected = (match[1], job.job_id, job.title, _position_url(job.url, base, domain, match[1]))
    if not _hydrate(http.company, http, job, expected, base, domain, cached_page):
        return False
    if not job.description or not job.country or not admissible(job):
        return False
    status = http.json(_endpoint(base, domain, "/open", pids=match[1]))
    return isinstance(status, dict) and set(status) == {match[1]} and status[match[1]] is True
