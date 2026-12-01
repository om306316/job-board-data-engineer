"""Bounded readers for the verified Capgemini, Sapient and Thoughtworks feeds.

Publicis search IDs identify location-specific documents, not necessarily distinct
iCIMS requisitions. Thoughtworks publishes an uncounted array; its coverage remains
explicitly incomplete. No employment type is inferred from a permanent contract.
"""
import json
import re
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import urlencode, urljoin, urlsplit

from .eligibility import INDIA, OTHER_LEVEL, potential_role, without_preferred
from .models import Job, canonical, text


CAPGEMINI_API = "https://cg-jobstream-api.azurewebsites.net/api/job-search"
PUBLICIS_API = "https://careers.publicissapient.com/bin/ps-redesign/careersJobsearch"
THOUGHTWORKS_API = "https://www.thoughtworks.com/rest/careersv2/jobs"
THOUGHTWORKS_SEARCH = "https://www.thoughtworks.com/en-in/careers/jobs"
PAGE_SIZE = 50
MAX_RECORDS = 5000
MAX_DETAILS = MAX_RECORDS
CAPGEMINI_BRANDS = frozenset(("Capgemini", "Capgemini Engineering", "Capgemini Invent"))
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
PUBLICIS_ID = r"\d{4}-\d+(?:-\d+)?"


def _error(message, kind="parser_or_query_error"):
    from .sources import SourceError
    return SourceError(message, kind)


def _start(http, source):
    jobs = []
    http.partial_jobs, http.progress_source, http.seen_count = jobs, source, 0
    http.discovery_errors, http.application_cache = [], {}
    return jobs


def _incomplete(http, message, kind="source_metadata_unavailable"):
    http.discovery_errors.append(message)
    http.discovery_failure_kind = kind


def _count(value):
    if type(value) is not int or not 0 <= value <= MAX_RECORDS:
        raise _error("Missing/invalid inventory total or record safety limit exceeded")
    return value


def _string(row, key):
    if not isinstance(row, dict):
        raise _error("Expected inventory record object")
    value = row.get(key)
    if not isinstance(value, str) or not value.strip():
        raise _error("Missing/invalid inventory field: " + key)
    return value.strip()


def _url(value, host, path):
    try:
        result = canonical(value)
        parts = urlsplit(result)
    except (TypeError, ValueError, AttributeError) as exc:
        raise _error("Invalid official detail/application URL") from exc
    if (parts.hostname != host or parts.port not in (None, 443)
            or not re.fullmatch(path, parts.path)):
        raise _error("Off-scope official detail/application URL")
    return result


def _json(http, url):
    http.allowed(url)
    value = http.json(url)
    if not isinstance(value, dict):
        raise _error("Expected inventory object")
    return value


def _page_rows(rows, total, offset):
    if not isinstance(rows, list) or len(rows) != min(PAGE_SIZE, total - offset):
        raise _error("Inventory pagination ended early or returned an unexpected page size")
    return rows


def _seen(http, seen, identifier):
    if identifier in seen:
        raise _error("Repeated inventory document ID: " + identifier)
    seen.add(identifier)
    http.seen_count = len(seen)


def _candidate(title):
    return potential_role(title) and not OTHER_LEVEL.search(title)


class _Attributes(HTMLParser):
    """Read employer component attributes without interpreting unrelated scripts."""

    def __init__(self, raw):
        super().__init__(convert_charrefs=True)
        self.elements = []
        self.feed(raw)

    def handle_starttag(self, tag, attrs):
        self.elements.append((tag, dict(attrs)))


def _publicis_url(identifier, value):
    if not re.fullmatch(PUBLICIS_ID, identifier):
        raise _error("Invalid Publicis inventory document ID")
    url = _url(urljoin("https://careers.publicissapient.com", value),
               "careers.publicissapient.com",
               r"/job-details/" + re.escape(identifier) + r"-[a-zA-Z0-9%-]+")
    if urlsplit(url).query:
        raise _error("Unexpected Publicis detail query")
    return url


def _publicis_application(identifier, value):
    requisition = identifier.split("-")[1]
    url = _url(value, "sapient-publicisgroupe.icims.com",
               r"/jobs/" + re.escape(requisition) + r"/job/login")
    if urlsplit(url).query:
        raise _error("Unexpected Publicis application query")
    return url


def _publicis_detail(job, raw):
    from .sources import still_open
    components = [attrs for _, attrs in _Attributes(raw).elements
                  if attrs.get("id") == "job-details-id"]
    if len(components) != 1:
        raise _error("Exact Publicis job-details component unavailable")
    try:
        props = json.loads(components[0]["data-react-props"])
    except (KeyError, TypeError, ValueError) as exc:
        raise _error("Invalid Publicis job-details component") from exc
    # The site's JSON-LD has invalid JavaScript escapes and a generic identifier.
    # Use its actual React job component, not a repaired/truncated JSON-LD summary.
    if not isinstance(props, dict) or props.get(":type") != "ps-redesign/components/jobDetails":
        raise _error("Unexpected Publicis job-details contract")
    requisition = "-".join(job.job_id.split("-")[:2])
    summary = text(_string(props, "description"))
    if (text(_string(props, "title")) != job.title
            or not re.match(r"Job ID:\s*" + re.escape(requisition) + r"\s*\|", summary)
            or len(summary.split("|")) != 3 or props.get("countryName") != "India"
            or not INDIA.search(summary.split("|")[1])):
        raise _error("Publicis detail identity/title/country mismatch")
    cta = props.get("primaryCta")
    if not isinstance(cta, dict) or text(cta.get("ctaLabel", "")).lower() != "apply now":
        raise _error("Publicis application acceptance unavailable", "application_verification_error")
    _publicis_application(job.job_id, cta.get("ctaLinkUrl"))
    bodies = {}
    for key in ("jobDescriptionSection", "qualificationDescriptionSection",
                "additionalInformationSection", "companyDetailsSection"):
        section = props.get(key)
        if not isinstance(section, dict) or not isinstance(section.get("body"), str):
            raise _error("Publicis full description/qualifications unavailable")
        bodies[key] = text(section["body"])
    if not bodies["jobDescriptionSection"] or not bodies["qualificationDescriptionSection"]:
        raise _error("Publicis full description/qualifications unavailable")
    if not still_open(" ".join(bodies.values()) + " " + summary):
        raise _error("Publicis job is no longer accepting applications",
                     "application_verification_error")
    job.location, job.country = summary.split("|")[1].strip(), "India"
    job.employment = _string(props, "typeOfEmployment")
    job.description = " ".join(bodies.values())
    job.required_qualifications = without_preferred(bodies["qualificationDescriptionSection"])
    job.posted = props.get("releasedDate")
    return True


def _capgemini_detail(job, raw):
    from .sources import Page, job_postings
    page = Page(raw)
    reference = job.job_id.rsplit("_", 1)[0]
    identities = re.findall(r'"internalId"\s*:\s*"([^"]+)"', raw)
    application_id = urlsplit(job.url).path.rstrip("/").rsplit("/", 1)[1]
    application_path = "/talentcommunity/apply/" + application_id + "/"
    applications = []
    for link, label in page.anchor_links:
        target = urljoin(job.url, link)
        if label.lower().startswith("apply now") and urlsplit(target).path == application_path:
            applications.append(_url(target, "careers.capgemini.com", application_path))
    if (job.title not in page.headings or not identities or set(identities) != {reference}
            or not applications):
        raise _error("Capgemini exact requisition/title/application link unavailable",
                     "application_verification_error")
    contracts = re.findall(
        r'<span\b[^>]*\bdata-careersite-propertyid=["\']shifttype["\'][^>]*>(.*?)</span>',
        raw, re.I | re.S)
    if len(contracts) > 1 and len({text(value) for value in contracts}) != 1:
        raise _error("Conflicting Capgemini employment metadata")
    job.employment = text(contracts[0]) if contracts else None
    for script in page.scripts:
        for value in job_postings(script):
            if text(value.get("title", "")) != job.title:
                continue
            # Only explicitly identified metadata may augment the verified feed.
            identifier = value.get("identifier")
            if isinstance(identifier, dict):
                identifier = identifier.get("value")
            if str(identifier) not in (reference, reference.split("-")[0], application_id):
                raise _error("Capgemini structured detail identity mismatch")
            locations = value.get("jobLocation", [])
            if isinstance(locations, dict):
                locations = [locations]
            countries = []
            for location in locations:
                address = location.get("address", {})
                country = address.get("addressCountry") if isinstance(address, dict) else None
                if isinstance(country, dict):
                    country = country.get("name")
                if country and country not in ("India", "IN"):
                    raise _error("Capgemini structured detail country mismatch")
                countries.append(country)
            if countries and all(country in ("India", "IN") for country in countries):
                job.country = "India"
            employment = value.get("employmentType")
            if isinstance(employment, list):
                employment = ", ".join(employment)
            if employment is not None:
                if not isinstance(employment, str):
                    raise _error("Invalid Capgemini employment metadata")
                job.employment = employment
    return True


def _thoughtworks_detail(job, raw):
    from .sources import Page
    page = Page(raw)
    elements = _Attributes(raw).elements
    urls = [attrs.get("href") for tag, attrs in elements
            if tag == "link" and attrs.get("rel") == "canonical"]
    embeds = [attrs for _, attrs in elements if attrs.get("id") == "ashby_embed"]
    if urls != [job.url] or job.title not in page.headings or not any(
            link == "#apply-job" and label.lower() == "apply now"
            for link, label in page.anchor_links) or len(embeds) != 1 or (
                embeds[0].get("data-jid") != job.job_id) or not any(
                    attrs.get("class") == "cmp-job-application__iframe"
                    and attrs.get("data-country") == "India" for _, attrs in elements):
        raise _error("Thoughtworks exact detail/title/application unavailable",
                     "application_verification_error")
    required = page.sections.get("Job qualifications")
    responsibilities = page.sections.get("Job responsibilities")
    if not required or not responsibilities:
        raise _error("Thoughtworks job description/qualifications unavailable")
    job.description = responsibilities + " " + required
    job.required_qualifications = without_preferred(required)
    # This detail contract currently publishes no employment type.
    job.employment = None
    return True


def _load_detail(job, http, cached_page=None):
    from .sources import still_open
    if job.source_kind == "publicis_sapient":
        _publicis_url(job.job_id, job.url)
    elif job.source_kind == "capgemini":
        if not re.fullmatch(r"\d+-[a-z]{2}_[A-Z]{2}_[A-Za-z0-9]+", job.job_id):
            raise _error("Invalid Capgemini requisition ID")
        _url(job.url, "careers.capgemini.com", r"/job/[^/]+/\d+/")
    elif job.source_kind == "thoughtworks":
        if not re.fullmatch(UUID, job.job_id):
            raise _error("Invalid Thoughtworks source-system UUID")
        _url(job.url, "www.thoughtworks.com",
             r"/en-in/careers/jobs/" + re.escape(job.job_id))
    else:
        raise _error("Unknown services application verification contract")
    http.allowed(job.url)
    final, raw = cached_page if cached_page is not None else http.get(job.url)
    http.allowed(final)
    if canonical(final) != job.url:
        raise _error("Official detail redirected away from the listed job",
                     "application_verification_error")
    if job.source_kind == "publicis_sapient":
        # The Publicis component embeds expiredJobText even for open jobs.
        _publicis_detail(job, raw)
    else:
        if not still_open(raw):
            raise _error("Official job is no longer accepting applications",
                         "application_verification_error")
        if job.source_kind == "capgemini":
            _capgemini_detail(job, raw)
        elif job.source_kind == "thoughtworks":
            _thoughtworks_detail(job, raw)
    return final, raw


def verify_services(job, http, cached_page=None):
    """Wire these three kinds here before generic sources.verify handling."""
    from .sources import admissible
    _load_detail(job, http, cached_page)
    return bool(admissible(job))


def _details(jobs, http):
    from .sources import SourceError, admissible
    for index, job in enumerate(jobs):
        if index >= MAX_DETAILS:
            job.rejection = "Detail verification safety limit exceeded"
            _incomplete(http, job.rejection + ": " + job.url, "application_verification_error")
            continue
        try:
            http.application_cache[job.job_id] = _load_detail(job, http)
            if (admissible(job) and job.tier == "needs_review"
                    and (job.rejection or "").startswith("Needs review:")):
                # Keep the review tier while allowing collect's live verification.
                job.rejection = None
            if job.rejection in ("Full-time employment unavailable",
                                 "India location unverified; remote alone is insufficient"):
                _incomplete(http, job.rejection + ": " + job.url)
        except SourceError as exc:
            job.rejection = "Official detail/application verification unavailable"
            if exc.kind in ("source_rate_limited", "portal_unavailable"):
                raise
            _incomplete(http, str(exc) + ": " + job.url, "application_verification_error")
        except (KeyError, TypeError, ValueError, AttributeError) as exc:
            job.rejection = "Official detail metadata malformed"
            _incomplete(http, str(exc) + ": " + job.url, "application_verification_error")
    return jobs


def capgemini(company, http):
    """Enumerate one-based Jobstream pages; count and total both mean all hits."""
    jobs, seen, total, offset = _start(http, CAPGEMINI_API), {}, None, 0
    while total is None or offset < total:
        url = CAPGEMINI_API + "?" + urlencode({
            "country_code": "in-en", "page": offset // PAGE_SIZE + 1, "size": PAGE_SIZE})
        data = _json(http, url)
        count = _count(data.get("count"))
        if (data.get("total") != count or type(data.get("total")) is not int
                or data.get("timed_out") not in (None, False)):
            raise _error("Capgemini inconsistent counts or query timeout")
        if total is not None and count != total:
            _incomplete(http, "Capgemini live inventory total changed during pagination",
                        "incomplete_enumeration")
        total = count
        for row in _page_rows(data.get("data"), total, offset):
            identifier = _string(row, "id")
            reference = _string(row, "ref")
            if (not re.fullmatch(r"\d+-[a-z]{2}_[A-Z]{2}_[A-Za-z0-9]+", identifier)
                    or not identifier.startswith(reference + "_")
                    or row.get("_id", identifier) != identifier
                    or row.get("source_ref") != "en-in:" + reference):
                raise _error("Capgemini inventory identity mismatch")
            title = text(_string(row, "title"))
            url = _url(_string(row, "apply_job_url"), "careers.capgemini.com",
                       r"/job/[^/]+/\d+/")
            identity = (reference, title, url)
            if identifier in seen:
                if seen[identifier] != identity:
                    raise _error("Conflicting Capgemini inventory identity: " + identifier)
                _incomplete(http, "Capgemini repeated identical posting during pagination",
                            "incomplete_enumeration")
                continue
            seen[identifier] = identity
            http.seen_count = len(seen)
            if (row.get("country_code") != "en-in"
                    or row.get("country_name") not in ("", "India")):
                raise _error("Capgemini India filter/country mismatch")
            if row.get("brand") not in CAPGEMINI_BRANDS:
                message = "Unverified Capgemini group brand skipped: " + str(row.get("brand"))
                if message not in http.discovery_errors:
                    _incomplete(http, message, "source_record_unavailable")
                continue
            if row.get("status") != "1" or row.get("deleted_at"):
                raise _error("Capgemini feed contains an inactive/unknown-status record")
            http.allowed(url)
            if _candidate(title):
                jobs.append(Job(company.name, identifier, title, url, _string(row, "location"),
                                text(_string(row, "description")),
                                employment=row.get("contract_type"),
                                country=row.get("country_name") or None,
                                level=row.get("experience_level"), source_kind="capgemini"))
        offset += min(PAGE_SIZE, total - offset)
    http.enumerated = len(seen)
    if len(seen) != total:
        _incomplete(http, "Capgemini unique count does not equal the last reported total",
                    "incomplete_enumeration")
    return _details(jobs, http), CAPGEMINI_API


def publicis_sapient(company, http):
    """Enumerate exact Solr location documents, preserving their distinct IDs."""
    jobs, seen, total, offset = _start(http, PUBLICIS_API), set(), None, 0
    while total is None or offset < total:
        url = PUBLICIS_API + "?" + urlencode({
            "searchType": "/search", "lang": "en", "q": "", "start": offset,
            "rows": PAGE_SIZE, "country": "India"})
        data = _json(http, url)
        header, response = data.get("responseHeader"), data.get("response")
        if not isinstance(header, dict) or not isinstance(response, dict):
            raise _error("Publicis search response contract unavailable")
        params = header.get("params", {})
        if not isinstance(params, dict):
            raise _error("Invalid Publicis query parameters")
        count = _count(response.get("numFound"))
        if (type(header.get("status")) is not int or header["status"] != 0
                or header.get("zkConnected") is not True
                or response.get("numFoundExact") is not True
                or type(response.get("start")) is not int or response["start"] != offset
                or params.get("fq") != 'countryName:("India")'
                or params.get("q") != "*" or params.get("qt") != "/search"
                or params.get("start") != str(offset) or params.get("rows") != str(PAGE_SIZE)
                or data.get("partialResults") not in (None, False)
                or header.get("partialResults") not in (None, False) or data.get("error")
                or (total is not None and total != count)):
            raise _error("Publicis query/filter/pagination incomplete or total changed")
        total, http.enumerated = count, count
        for row in _page_rows(response.get("docs"), total, offset):
            identifier, requisition = _string(row, "id"), _string(row, "jobId")
            if not re.fullmatch(PUBLICIS_ID, identifier) or requisition != "-".join(
                    identifier.split("-")[:2]):
                raise _error("Publicis document/requisition identity mismatch")
            _seen(http, seen, identifier)
            if row.get("countryName") != "India":
                raise _error("Publicis India filter returned a different/unknown country")
            title = text(_string(row, "name"))
            url = _publicis_url(identifier, _string(row, "jobDetailUrl"))
            _publicis_application(identifier, _string(row, "jobUrl"))
            http.allowed(url)
            if _candidate(title):
                jobs.append(Job(company.name, identifier, title, url,
                                _string(row, "displayLocation"), "",
                                employment=row.get("typeOfEmployment"), country="India",
                                posted=row.get("releasedDate"), level=row.get("experienceLevel"),
                                source_kind="publicis_sapient"))
        offset += min(PAGE_SIZE, total - offset)
    return _details(jobs, http), PUBLICIS_API


def thoughtworks(company, http):
    jobs = _start(http, THOUGHTWORKS_API)
    http.allowed(THOUGHTWORKS_SEARCH)
    final, raw = http.get(THOUGHTWORKS_SEARCH)
    http.allowed(final)
    components = [attrs for _, attrs in _Attributes(raw).elements if "data-jobs-url" in attrs]
    if (canonical(final) != THOUGHTWORKS_SEARCH or len(components) != 1
            or components[0].get("data-jobs-url") != THOUGHTWORKS_API
            or components[0].get("data-job-page-path") != THOUGHTWORKS_SEARCH + "/job"
            or components[0].get("data-runmode") != "publish"
            or components[0].get("data-country-code") != "in"):
        raise _error("Thoughtworks employer-linked feed/detail URL contract changed")
    data = _json(http, THOUGHTWORKS_API)
    rows, locations = data.get("jobs"), data.get("countriesLocationsMap")
    if (not isinstance(rows, list) or len(rows) > MAX_RECORDS
            or not isinstance(locations, dict) or not isinstance(locations.get("India"), list)):
        raise _error("Thoughtworks jobs/country-map contract unavailable or safety limit exceeded")
    if any(key in data for key in ("total", "count", "hasMore", "next", "nextPage", "pagination")):
        raise _error("Thoughtworks previously uncounted inventory contract changed")
    _incomplete(http, "Thoughtworks published jobs array has no independent total/completeness "
                "contract; full inventory coverage cannot be proven", "incomplete_enumeration")
    seen = set()
    for row in rows:
        identifier = _string(row, "sourceSystemId")
        if not re.fullmatch(UUID, identifier):
            raise _error("Invalid Thoughtworks source-system UUID")
        _seen(http, seen, identifier)
        country = _string(row, "country")
        title, location = text(_string(row, "name")), _string(row, "location")
        if country not in locations:
            raise _error("Thoughtworks job country missing from country map")
        if country != "India":
            continue
        if not INDIA.search(location) or not locations["India"]:
            raise _error("Thoughtworks India location metadata unavailable")
        try:
            updated = datetime.strptime(_string(row, "updatedAt"), "%d-%m-%Y").date().isoformat()
        except ValueError as exc:
            raise _error("Invalid Thoughtworks updated date (not a posting date)") from exc
        if _candidate(title):
            # This is the employer's observed publish-mode getShortenedJobDetailsPath.
            url = THOUGHTWORKS_SEARCH + "/" + identifier
            http.allowed(url)
            jobs.append(Job(company.name, identifier, title, url, location, "",
                            country="India", updated=updated,
                            arrangement=row.get("locationType"), source_kind="thoughtworks"))
    http.enumerated = len(seen)
    return _details(jobs, http), THOUGHTWORKS_API


READERS = {"capgemini": capgemini, "publicis_sapient": publicis_sapient,
           "thoughtworks": thoughtworks}
