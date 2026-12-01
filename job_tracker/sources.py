"""Public official adapters; unknown/dynamic portals remain explicitly incomplete."""
import base64
import json
import random
import re
import threading
import time
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from html import unescape
from html.parser import HTMLParser
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, quote, urlencode, urljoin, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .eligibility import OTHER_LEVEL, evaluate, potential_role, without_preferred
from .profile import SEARCH_TERMS
from .models import Company, Coverage, Job, canonical, text


class SourceError(RuntimeError):
    def __init__(self, message, kind="parser_or_query_error"):
        super().__init__(message)
        self.kind = kind


ATS_HOSTS = {
    "boards.greenhouse.io", "job-boards.greenhouse.io", "job-boards.eu.greenhouse.io",
    "boards-api.greenhouse.io", "jobs.lever.co", "api.lever.co",
    "jobs.ashbyhq.com", "api.ashbyhq.com", "jobs.smartrecruiters.com",
    "careers.smartrecruiters.com", "api.smartrecruiters.com",
}


def employer_host(host, seed):
    host, seed = host.lower(), seed.lower()
    # Keep tenant scope on shared Workday domains.
    if seed.endswith((".myworkdayjobs.com", ".myworkdaysite.com", ".eightfold.ai",
                      ".darwinbox.in", ".mynexthire.com", ".turbohire.co", ".avature.net",
                      ".sensehq.com", ".njoyn.com")):
        return host == seed
    labels = 3 if seed.endswith((".co.in", ".bank.in", ".co.uk", ".com.au")) else 2
    seed = ".".join(seed.split(".")[-labels:])
    return host == seed or host.endswith("." + seed)


class RestrictedRedirect(HTTPRedirectHandler):
    def __init__(self, allowed):
        self.allowed = allowed

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self.allowed(newurl)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class Http:
    eightfold_lock = threading.Lock()
    eightfold_last_request = 0.0
    workday_lock = threading.Lock()
    workday_last_request = 0.0
    workday_not_before = 0.0
    host_gate_lock = threading.Lock()
    host_gates = {}

    def __init__(self, company: Company, timeout=20, retries=2):
        self.company = company
        self.timeout = timeout
        self.retries = retries
        self.opener = build_opener(RestrictedRedirect(self.allowed))
        self.request_count = 0
        self.wait_seconds = 0.0

    def allowed(self, url):
        parts = urlsplit(canonical(url))
        seed = urlsplit(self.company.career_url).hostname
        if parts.hostname == seed and seed.endswith(".myworkdaysite.com"):
            tenant, board = workday_coordinates(self.company.career_url)
            scope = re.escape(tenant) + "/" + re.escape(board)
            if not (re.match(r"^/wday/cxs/" + scope + r"(?:/|$)", parts.path)
                    or re.match(r"^/(?:[a-z]{2}(?:-[A-Z]{2})?/)?recruiting/" +
                                scope + r"(?:/|$)", parts.path)):
                raise SourceError("Off-tenant Workday shared-host URL", "unverified_portal_redirect")
        if parts.port not in (None, 443):
            raise SourceError("Unexpected URL port")
        if (not employer_host(parts.hostname, seed) and parts.hostname not in ATS_HOSTS
                and parts.hostname not in self.company.trusted_hosts):
            raise SourceError("Off-domain official-source redirect/link: " + parts.hostname,
                              "unverified_portal_redirect")

    def get(self, url, payload=None, *, form=None):
        self.allowed(url)
        if form is not None and (payload is not None or not isinstance(form, dict)
                                 or any(not isinstance(key, str) or not isinstance(value, str)
                                        for key, value in form.items())):
            raise SourceError("Invalid or conflicting public search form payload")
        body = json.dumps(payload).encode() if payload is not None else None
        if form is not None:
            body = urlencode(form).encode()
        for attempt in range(self.retries + 1):
            eightfold_source = self.company.kind in ("eightfold", "eightfold_apply")
            workday_source = self.company.kind == "workday"
            host = urlsplit(url).hostname
            with Http.host_gate_lock:
                if host not in Http.host_gates:
                    Http.host_gates[host] = [threading.Lock(), 0.0]
                gate = Http.host_gates[host]
            with Http.eightfold_lock if eightfold_source else Http.workday_lock if workday_source else gate[0]:
                last = (Http.eightfold_last_request if eightfold_source else
                        Http.workday_last_request if workday_source else gate[1])
                interval = 3.0 if eightfold_source else 2.0 if workday_source else .15
                wait = max(0, interval - (time.monotonic() - last),
                           Http.workday_not_before - time.monotonic() if workday_source else 0)
                self.wait_seconds += wait
                time.sleep(wait)
                if eightfold_source:
                    Http.eightfold_last_request = time.monotonic()
                elif workday_source:
                    Http.workday_last_request = time.monotonic()
                else:
                    gate[1] = time.monotonic()
            req = Request(url, data=body, headers={
                "User-Agent": "IndiaJobTracker/1.0 (public careers read-only)",
                "Accept": "application/json,text/html",
                "Content-Type": "application/x-www-form-urlencoded" if form is not None else "application/json",
            })
            try:
                self.request_count += 1
                with self.opener.open(req, timeout=self.timeout) as response:
                    raw = response.read(16_000_001)
                    if len(raw) > 16_000_000:
                        raise SourceError("Response exceeds safety limit; coverage incomplete")
                    return response.url, raw.decode("utf-8", "replace")
            except HTTPError as exc:
                if exc.code not in (429, 500, 502, 503, 504) or attempt == self.retries:
                    raise SourceError("HTTP {}: {}".format(exc.code, url),
                                      "source_rate_limited" if exc.code == 429 else "portal_unavailable") from exc
                delay = exc.headers.get("Retry-After", "")
                seconds = (15 * 2 ** attempt if exc.code == 429 else 2 ** attempt) + random.uniform(0, 1)
                if delay.isdigit():
                    seconds = int(delay)
                elif delay:
                    try:
                        until = parsedate_to_datetime(delay)
                        seconds = max(0, (until - datetime.now(timezone.utc)).total_seconds())
                    except (TypeError, ValueError, OverflowError) as malformed:
                        raise SourceError("Invalid Retry-After header: " + url) from malformed
                if seconds > 60:
                    raise SourceError("HTTP {} requires a longer Retry-After; retry next run: {}".format(
                        exc.code, url), "source_rate_limited" if exc.code == 429 else "portal_unavailable") from exc
                if workday_source and exc.code == 429:
                    with Http.workday_lock:
                        Http.workday_not_before = max(Http.workday_not_before, time.monotonic() + seconds)
                self.wait_seconds += seconds
                time.sleep(seconds)
            except (URLError, TimeoutError, OSError, HTTPException) as exc:
                if attempt == self.retries:
                    raise SourceError("{}: {}".format(url, exc), "portal_unavailable") from exc
                self.wait_seconds += 2 ** attempt
                time.sleep(2 ** attempt)
        raise SourceError("Request attempts exhausted")

    def json(self, url, payload=None):
        _, raw = self.get(url, payload)
        try:
            return json.loads(raw)
        except json.JSONDecodeError as exc:
            raise SourceError("Expected JSON: " + url) from exc


class Page(HTMLParser):
    def __init__(self, raw):
        super().__init__()
        self.links = []
        self.scripts = []
        self.script_type = None
        self.script = []
        self.has_form = False
        self.headings = []
        self.heading = None
        self.heading_parts = []
        self.base = None
        self.anchor_links = []
        self.anchor = None
        self.anchor_parts = []
        self.json_scripts = []
        self.heading_details = []
        self.next_paragraph_heading = None
        self.paragraph_heading = None
        self.paragraph_parts = []
        self.section_parts = []
        self.section = None
        self.sections = {}
        self.feed(raw)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "base" and attrs.get("href"):
            self.base = attrs["href"]
        if tag == "a" and attrs.get("href"):
            self.anchor = attrs["href"]
            self.anchor_parts = []
        if tag in ("a", "iframe") and (attrs.get("href") or attrs.get("src")):
            self.links.append(attrs.get("href") or attrs["src"])
        if tag == "form":
            self.has_form = True
        if tag in ("h1", "h2"):
            if self.section:
                self.sections[self.section] = " ".join(" ".join(self.section_parts).split())
                self.section = None
                self.section_parts = []
            self.heading = tag
            self.heading_parts = []
        if tag == "p" and self.next_paragraph_heading:
            self.paragraph_heading = self.next_paragraph_heading
            self.paragraph_parts = []
            self.next_paragraph_heading = None
        if tag == "script":
            self.script_type = attrs.get("type", "")
            self.script = []

    def handle_data(self, data):
        if self.script_type is not None:
            self.script.append(data)
        if self.heading:
            self.heading_parts.append(data)
        if self.anchor:
            self.anchor_parts.append(data)
        if self.paragraph_heading:
            self.paragraph_parts.append(data)
        if self.section and not self.heading and self.script_type is None:
            self.section_parts.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.anchor:
            self.anchor_links.append((self.anchor, " ".join(" ".join(self.anchor_parts).split())))
            self.anchor = None
        if tag == self.heading:
            self.headings.append(" ".join(" ".join(self.heading_parts).split()))
            if tag == "h2":
                self.section = self.headings[-1]
                self.section_parts = []
            self.next_paragraph_heading = self.headings[-1] if tag == "h1" else None
            self.heading = None
        if tag == "p" and self.paragraph_heading:
            self.heading_details.append((self.paragraph_heading, " ".join(
                " ".join(self.paragraph_parts).split())))
            self.paragraph_heading = None
        if tag == "script" and self.script_type is not None:
            if self.script_type == "application/ld+json":
                if "".join(self.script).strip() == "$GOOGLE_LD":
                    raise SourceError("Unexpanded JobPosting JSON-LD template; browser-rendered "
                                      "inventory needs a separately verified reader",
                                      "source_metadata_unavailable")
                try:
                    self.scripts.append(json.loads("".join(self.script)))
                except json.JSONDecodeError as exc:
                    raise SourceError("Malformed JobPosting JSON-LD") from exc
            elif self.script_type == "application/json":
                try:
                    self.json_scripts.append(json.loads("".join(self.script)))
                except json.JSONDecodeError as exc:
                    raise SourceError("Malformed embedded public JSON") from exc
            self.script_type = None


def job_postings(value):
    if isinstance(value, list):
        for child in value:
            yield from job_postings(child)
    elif isinstance(value, dict):
        kind = value.get("@type", [])
        if kind == "JobPosting" or (isinstance(kind, list) and "JobPosting" in kind):
            yield value
        else:
            for child in value.values():
                if isinstance(child, (dict, list)):
                    yield from job_postings(child)


def structured_job(company, value, page_url, expected_job=None):
    title = text(value["title"])
    identifier = value.get("identifier")
    if isinstance(identifier, dict):
        identifier = identifier.get("value")
    identities = [expected_job.job_id] if expected_job else []
    if expected_job and expected_job.source_kind == "eightfold" and expected_job.verification_url:
        position = dict(parse_qsl(urlsplit(expected_job.verification_url).query)).get("position_id")
        if position:
            identities.append(position)
    expected_urls = {canonical(expected_job.url)} if expected_job else set()
    if expected_job and expected_job.source_kind == "greenhouse":
        if expected_job.verification_url:
            expected_urls.add(canonical(expected_job.verification_url))
        if employer_host(urlsplit(page_url).hostname, urlsplit(company.career_url).hostname):
            expected_urls.add(canonical(page_url))
    if not identifier and expected_job and (
            canonical(value.get("url") or page_url) in expected_urls
            and title == expected_job.title
            and any(re.search(r"(?<![A-Za-z0-9])" + re.escape(identity)
                              + r"(?![A-Za-z0-9])", page_url) for identity in identities)):
        identifier = expected_job.job_id
    if not identifier:
        raise SourceError("JobPosting has no explicit ID: " + page_url)
    locations = value.get("jobLocation", [])
    if isinstance(locations, dict):
        locations = [locations]
    rendered, countries = [], []
    for location in locations:
        address = location.get("address", {})
        if isinstance(address, str):
            rendered.append(address)
            continue
        country = address.get("addressCountry")
        if isinstance(country, dict):
            country = country.get("name")
        countries.append(country)
        rendered.append(", ".join(str(address[k]) for k in
                                  ("addressLocality", "addressRegion", "addressCountry")
                                  if address.get(k) and isinstance(address[k], str)))
    for requirement in value.get("applicantLocationRequirements", []) if isinstance(
            value.get("applicantLocationRequirements"), list) else [
                value.get("applicantLocationRequirements", {})]:
        if isinstance(requirement, dict) and requirement.get("name"):
            rendered.append(requirement["name"])
    employment = value.get("employmentType")
    if isinstance(employment, list):
        employment = ", ".join(employment)
    return Job(company.name, str(identifier), title,
               canonical(value.get("url") or page_url), "; ".join(rendered),
               text(value.get("description", "")), employment=employment,
               posted=value.get("datePosted"), updated=value.get("dateModified"),
               country=countries[0] if len(set(countries)) == 1 else None,
               arrangement="Remote" if value.get("jobLocationType") == "TELECOMMUTE" else None)


def still_open(raw):
    page_text = text(raw)
    return not re.search(
        r"(?:job|position|opening) (?:is |has been )?(?:no longer available|closed|filled)|"
        r"no longer accepting applications|job not found|position not found",
        page_text, re.I)


def admissible(job):
    return evaluate(job, require_verified=False) or job.tier == "needs_review"


def application_page(job, http):
    final, raw = http.get(job.verification_url if job.source_kind == "greenhouse" else job.url)
    if job.source_kind == "greenhouse":
        board = urlsplit(job.verification_url).path.strip("/").split("/")[0]
        widget = re.search(
            r'<script[^>]+src=["\']https://boards\.greenhouse\.io/embed/job_board/js\?for=([^"\'&]+)',
            raw, re.I)
        if widget and widget.group(1).lower() == board.lower():
            return http.get("https://boards.greenhouse.io/embed/job_app?" +
                            urlencode({"for": board, "token": job.job_id}))
    return final, raw


def verify(job, http, cached_page=None, fresh_metadata=None):
    if job.source_kind == "globallogic":
        from .globallogic import verify as verify_globallogic
        return verify_globallogic(job, http, cached_page)
    if job.source_kind == "njoyn":
        from .njoyn import verify as verify_njoyn
        return verify_njoyn(job, http, cached_page)
    if job.source_kind == "sensehq":
        from .sensehq import verify as verify_sensehq
        return verify_sensehq(job, http, cached_page)
    if job.source_kind == "avature":
        from .avature import verify as verify_avature
        return verify_avature(job, http, cached_page)
    if job.source_kind == "eightfold_apply":
        from .eightfold_apply import verify as verify_eightfold_apply
        return verify_eightfold_apply(job, http, cached_page)
    if job.source_kind in ("capgemini", "publicis_sapient", "thoughtworks"):
        from .services_inventories import verify_services
        return verify_services(job, http, cached_page)
    if job.source_kind == "successfactors":
        from .successfactors import verify as verify_successfactors
        return verify_successfactors(job, http, cached_page)
    if job.source_kind in ("goldman", "deshaw"):
        from .official_inventories import verify_inventory
        return verify_inventory(job, http)
    if job.source_kind == "sharechat":
        data = http.json(job.verification_url, {
            "source": "careers", "id": "", "code": "", "reqId": int(job.job_id)})
        detail = data.get("data", {}).get("reqDetailsBO", {})
        context = data.get("data", {})
        if (data.get("status") != 200 or str(detail.get("reqId")) != job.job_id
                or detail.get("reqTitle") != job.title or detail.get("requisitionPublished") is not True):
            return False
        active, maximum = context.get("activeApplicationCount"), context.get("maxActiveApplication")
        if (type(active) is not int or type(maximum) is not int or not 0 <= active < maximum):
            return False
        job.description = text(detail.get("jdDisplay", ""))
        stated = stated_experience(detail.get("expMin"), detail.get("expMax"))
        job.required_qualifications = (stated + ". " + without_preferred(job.description)) if stated else None
        job.location = "; ".join(p["office"] for p in detail.get("locationList", []) if p.get("office"))
        if not admissible(job):
            return False
        final, raw = http.get(job.url)
        return canonical(final) == canonical(job.url) and still_open(raw)
    if job.verification_url and job.source_kind != "greenhouse":
        data = fresh_metadata if fresh_metadata is not None else http.json(job.verification_url)
        if job.source_kind == "workday":
            detail = data.get("jobPostingInfo", {})
            accepting = detail.get("canApply") is True and detail.get("posted") is True
            identifier, title = detail.get("jobReqId"), detail.get("title")
            job.description = text(detail.get("jobDescription", ""))
            if detail.get("timeType") is not None:
                job.employment = detail["timeType"]
            job.location = "; ".join([detail.get("location", "")] +
                                     (detail.get("additionalLocations") or []))
            country = detail.get("country")
            job.country = country.get("descriptor") if isinstance(country, dict) else country
        elif job.source_kind == "eightfold":
            detail = data.get("data", {})
            accepting = detail.get("positionUserActions", {}).get("applyAction", {}).get(
                "status") in ("allowed", "log_in")
            identifier, title = detail.get("displayJobId") or detail.get("atsJobId"), detail.get("name")
            job.description = text(detail.get("jobDescription", ""))
            job.location = "; ".join(detail.get("locations", []))
            employment = detail.get("efcustomTextEmploymentType") or detail.get("efcustomTextTimeType")
            if isinstance(employment, list):
                employment = "; ".join(employment) or None
            if employment is not None:
                job.employment = employment
            job.arrangement = detail.get("workLocationOption")
        elif job.source_kind == "smartrecruiters":
            detail = data
            accepting = detail.get("active") is True and detail.get("visibility") == "PUBLIC"
            identifier, title = detail.get("id"), detail.get("name")
            location = detail.get("location", {})
            job.location = location.get("fullLocation", location.get("city", ""))
            job.country = location.get("country")
            job.employment = detail.get("typeOfEmployment", {}).get("label")
            job.description = " ".join(text(section.get("text", "")) for section in
                                      detail.get("jobAd", {}).get("sections", {}).values())
        else:
            raise SourceError("Unknown application verification contract")
        if not accepting or str(identifier) != job.job_id or title != job.title:
            return False
        if not admissible(job):
            return False
        final, raw = cached_page or http.get(job.url)
        return canonical(final) == canonical(job.url) and still_open(raw)
    final, raw = cached_page or application_page(job, http)
    http.allowed(final)
    if not still_open(raw):
        return False
    page = Page(raw)
    if http.company.name == "Amazon":
        basic = next((value for heading, value in page.sections.items()
                      if heading.lower() == "basic qualifications"), None)
        if basic is None:
            section = re.search(r"<h3[^>]*>\s*basic qualifications\s*</h3>(.*?)"
                                r"(?=<h[23][^>]*>|$)", raw, re.I | re.S)
            basic = text(section.group(1)) if section else None
        if basic is not None:
            job.required_qualifications = basic
            if not admissible(job):
                return False
    title_present = " ".join(job.title.lower().split()) in [
        heading.lower() for heading in page.headings]
    if job.source_kind == "greenhouse" and page.has_form:
        document_title = re.search(r"<title[^>]*>(.*?)</title>", raw, re.I | re.S)
        if document_title:
            title_present = title_present or text(document_title.group(1)).lower() == (
                "Job Application for {} at {}".format(job.title, job.company).lower())
    # A generic careers redirect is not an application page, even if HTTP 200.
    application = page.has_form or bool(re.search(
        r"\bapply (?:now|for this job|for this position)|submit application\b|"
        r'id=["\']application[_-]form', unescape(raw), re.I))
    id_present = bool(re.search(r"(?<![A-Za-z0-9])" + re.escape(job.job_id) +
                                r"(?![A-Za-z0-9])", unescape(raw)))
    for script in page.scripts:
        for posting in job_postings(script):
            detail = structured_job(http.company, posting, final, job)
            if detail.job_id == job.job_id:
                title_present = detail.title == job.title
                candidate = Job(**job.data())
                if detail.location:
                    candidate.location, candidate.country = detail.location, detail.country
                for field in ("description", "employment", "posted", "updated", "arrangement",
                              "required_qualifications"):
                    if getattr(detail, field):
                        setattr(candidate, field, getattr(detail, field))
                if not admissible(candidate):
                    return False
                for field in ("location", "country", "description", "employment", "posted", "updated",
                              "arrangement", "required_qualifications"):
                    setattr(job, field, getattr(candidate, field))
                deadline = posting.get("validThrough")
                if deadline and expired(deadline):
                    return False
                id_present = True
                application = application or posting.get("directApply") is True
    accepted = title_present and id_present and application
    if accepted and job.source_kind == "talentbrew":
        links = {urljoin(final, link) for link, label in page.anchor_links
                 if label.lower() == "apply now"
                 and dict(parse_qsl(urlsplit(link).query)).get("pipelineId") == job.job_id
                 and urlsplit(link).hostname in http.company.trusted_hosts}
        if len(links) != 1:
            return False
        apply_final, apply_raw = http.get(links.pop())
        accepted = (dict(parse_qsl(urlsplit(apply_final).query)).get("pipelineId") == job.job_id
                    and still_open(apply_raw) and job.title in Page(apply_raw).headings)
    if accepted:
        job.url = canonical(final)
    return accepted


def expired(value):
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if date.tzinfo is None:
            date = date.replace(tzinfo=timezone.utc)
        return date < datetime.now(timezone.utc)
    except (ValueError, TypeError) as exc:
        raise SourceError("Invalid application deadline") from exc


def metadata(items, pattern):
    values = []
    for item in items:
        if re.search(pattern, item.get("name", ""), re.I) and item.get("value") is not None:
            value = item["value"]
            values.extend(value if isinstance(value, list) else [str(value)])
    return "; ".join(values) or None


def greenhouse(company, http, board):
    base = "https://boards-api.greenhouse.io/v1/boards/" + quote(board, safe="")
    data = http.json(base + "/jobs?content=true")
    rows = data.get("jobs")
    if not isinstance(rows, list) or data.get("meta", {}).get("total", len(rows)) != len(rows):
        raise SourceError("Greenhouse response incomplete or schema changed")
    jobs = []
    for row in rows:
        identity = re.sub(r"[^a-z0-9]", "", row.get("company_name", "").lower())
        expected = re.sub(r"[^a-z0-9]", "", company.name.lower())
        if expected not in identity:
            raise SourceError("Greenhouse employer identity mismatch")
        items = row.get("metadata") or []
        job = Job(company.name, str(row["id"]), row["title"], canonical(row["absolute_url"]),
                  metadata(items, r"posting location|job location") or row["location"]["name"],
                  text(row.get("content", "")),
                  employment=metadata(items, r"employment type|job type"),
                  posted=row.get("first_published"), updated=row.get("updated_at"),
                  level=metadata(items, r"job level"),
                  arrangement=metadata(items, r"working model|workplace|work arrangement"),
                  source_kind="greenhouse",
                  verification_url="https://job-boards.greenhouse.io/{}/jobs/{}".format(
                      quote(board, safe=""), quote(str(row["id"]), safe="")))
        if row.get("application_deadline") and expired(row["application_deadline"]):
            job.rejection = "Application deadline passed"
        jobs.append(job)
    return jobs, base + "/jobs?content=true"


def lever(company, http, board):
    base = "https://api.lever.co/v0/postings/" + quote(board, safe="")
    jobs, offset, ids = [], 0, set()
    while True:
        rows = http.json(base + "?mode=json&limit=100&skip=" + str(offset))
        if not isinstance(rows, list):
            raise SourceError("Lever response schema changed")
        for row in rows:
            if row["id"] in ids:
                raise SourceError("Lever repeated page")
            ids.add(row["id"])
            categories = row.get("categories", {})
            if urlsplit(row["hostedUrl"]).path.strip("/").split("/")[0].lower() != board.lower():
                raise SourceError("Lever tenant URL mismatch")
            description = (row.get("descriptionPlain") or "") + " " + " ".join(
                text((item.get("text") or "") + ": " + (item.get("content") or "")) for item in row.get("lists", [])) + " " + (
                    row.get("additionalPlain") or "")
            locations = categories.get("allLocations") or [categories.get("location", "")]
            jobs.append(Job(company.name, row["id"], row["text"], canonical(row["hostedUrl"]),
                            "; ".join(locations), text(description),
                            employment=categories.get("commitment"),
                            arrangement=row.get("workplaceType")))
        if len(rows) < 100:
            break
        offset += len(rows)
        if offset > 20000:
            raise SourceError("Lever pagination safety limit reached")
    http.enumerated = len(ids)
    return jobs, base


def ashby(company, http, board):
    url = "https://api.ashbyhq.com/posting-api/job-board/" + quote(board, safe="")
    data = http.json(url)
    if not isinstance(data.get("jobs"), list):
        raise SourceError("Ashby response schema changed")
    jobs = []
    for row in data["jobs"]:
        if row.get("isListed") is False:
            continue
        if urlsplit(row["jobUrl"]).path.strip("/").split("/")[0].lower() != board.lower():
            raise SourceError("Ashby tenant URL mismatch")
        identifier = row.get("id") or urlsplit(row["jobUrl"]).path.rstrip("/").rsplit("/", 1)[-1]
        locations = [row.get("location", "")]
        locations.extend(loc.get("location", "") for loc in row.get("secondaryLocations", []))
        countries = []
        for address in [row.get("address", {})] + [
                loc.get("address", {}) for loc in row.get("secondaryLocations", [])]:
            postal = address.get("postalAddress") if address is not None else None
            country = postal.get("addressCountry") if postal is not None else None
            countries.append(country)
            if country:
                locations.append(country)
        jobs.append(Job(company.name, identifier, row["title"], canonical(row["jobUrl"]),
                        "; ".join(locations), text(row.get("descriptionHtml", "")),
                        employment=row.get("employmentType"), posted=row.get("publishedAt"),
                        country=countries[0] if len(set(countries)) == 1 else None,
                        arrangement=row.get("workplaceType")))
    return jobs, url


def workday_coordinates(url):
    parts = urlsplit(url)
    if parts.hostname.endswith(".myworkdaysite.com"):
        match = re.fullmatch(r"/(?:[a-z]{2}(?:-[A-Z]{2})?/)?recruiting/"
                             r"([A-Za-z0-9_-]+)/([A-Za-z0-9_-]+)/?", parts.path)
        if not match:
            raise SourceError("Workday shared-host tenant/site path unavailable")
        return match.groups()
    return parts.hostname.split(".")[0], parts.path.strip("/").split("/")[-1]


def workday(company, http, url):
    if not company.additional_urls:
        return workday_inventory(company, http, url)
    jobs, identifiers, errors, failures, completed = [], set(), [], [], 0
    for inventory in (url,) + company.additional_urls:
        http.allowed(inventory)
        try:
            rows, _ = workday_inventory(company, http, inventory)
            completed += 1
        except (SourceError, KeyError, TypeError, ValueError, AttributeError) as exc:
            errors.append(inventory + ": " + str(exc))
            failures.append(getattr(exc, "kind", "parser_or_query_error"))
            rows = getattr(http, "partial_jobs", [])
        jobs.extend(rows)
        identifiers.update(getattr(http, "inventory_ids", set()))
        errors.extend(getattr(http, "discovery_errors", []))
    http.partial_jobs, http.discovery_errors = jobs, errors
    http.seen_count = http.enumerated = len(identifiers)
    http.progress_source = url
    if failures:
        http.discovery_failure_kind = failures[0]
    if not completed:
        raise SourceError("No verified Workday inventory completed: " + "; ".join(errors),
                          failures[0] if failures else "source_record_unavailable")
    return jobs, url


def workday_inventory(company, http, url):
    parts = urlsplit(url)
    tenant, board = workday_coordinates(url)
    base = "https://" + parts.hostname + "/wday/cxs/" + tenant + "/" + board
    offset, total, summaries, seen = 0, None, [], set()
    http.inventory_ids = seen
    facets = {}
    http.progress_source = base
    http.partial_jobs = []
    http.seen_count = 0
    http.discovery_errors = []
    initial = http.json(base + "/jobs", {"limit": 20, "offset": 0,
                                       "searchText": "", "appliedFacets": {}})

    def facet_nodes(value):
        if isinstance(value, dict):
            yield value
            for child in value.values():
                yield from facet_nodes(child)
        elif isinstance(value, list):
            for child in value:
                yield from facet_nodes(child)

    for facet in facet_nodes(initial.get("facets", [])):
        if (facet.get("facetParameter") not in ("locationCountry", "locationHierarchy1")
                and str(facet.get("descriptor", "")).lower() != "country"):
            continue
        india = [v["id"] for v in facet.get("values", [])
                 if isinstance(v, dict) and v.get("descriptor") == "India"]
        if india and facet.get("facetParameter"):
            facets = {facet["facetParameter"]: india}
            break
    while total is None or offset < total:
        data = initial if offset == 0 and not facets else http.json(
            base + "/jobs", {"limit": 20, "offset": offset,
                            "searchText": "", "appliedFacets": facets})
        rows = data.get("jobPostings")
        if not isinstance(rows, list) or not isinstance(data.get("total"), int):
            raise SourceError("Workday schema changed")
        # Workday returns a zero sentinel after the first page, even with rows.
        if total is not None and data["total"] not in (0, total):
            raise SourceError("Workday total changed during pagination; retry next run")
        if total is None:
            total = data["total"]
            if total >= 2000:
                raise SourceError("Workday search is capped at 2000 results; narrower verified facets required")
            http.enumerated = total
        if not rows and offset < total:
            raise SourceError("Workday pagination ended early")
        for row in rows:
            path = row.get("externalPath")
            fields = row.get("bulletFields") or []
            key = path or ("requisition", str(fields[0]) if fields else "")
            if not path and (not fields or not isinstance(fields[0], str)):
                raise SourceError("Workday record has no application path or requisition identity")
            if key in seen:
                raise SourceError("Workday repeated page")
            seen.add(key)
            http.seen_count = len(seen)
            if not path:
                http.discovery_errors.append(
                    "Workday requisition {} has no public title/application path".format(fields[0]))
                continue
            if potential_role(row["title"], company.name) and not OTHER_LEVEL.search(row["title"]):
                summaries.append(path)
        offset += len(rows)
        if total > 20000:
            raise SourceError("Workday safety limit reached")
    if len(seen) != total:
        raise SourceError("Workday listing count mismatch")
    jobs = []
    http.partial_jobs = jobs
    for path in summaries:
        detail = http.json(base + path).get("jobPostingInfo")
        if not isinstance(detail, dict):
            raise SourceError("Workday detail schema changed")
        locations = [detail.get("location", "")]
        locations.extend(detail.get("additionalLocations", []))
        jobs.append(Job(company.name, detail["jobReqId"], detail["title"],
                        canonical(detail.get("externalUrl") or url.rstrip("/") + path),
                        "; ".join(locations), text(detail.get("jobDescription", "")),
                        employment=detail.get("timeType"), posted=detail.get("startDate"),
                        source_kind="workday", verification_url=base + path,
                        country=(detail.get("country") or {}).get("descriptor")
                        if isinstance(detail.get("country"), dict) else detail.get("country")))
    return jobs, base


def eightfold(company, http, query=""):
    parts = urlsplit(company.career_url)
    base = "https://" + parts.netloc
    bootstrap = (company.career_url, company.board)
    if getattr(http, "eightfold_bootstrap", None) != bootstrap:
        _, config = http.get(company.career_url)
        domain = re.search(r'_EF_GROUP_ID\s*=\s*["\']([^"\']+)', config)
        if not domain or domain.group(1) != company.board:
            raise SourceError("Eightfold public employer-domain configuration mismatch")
        http.eightfold_bootstrap = bootstrap
    offset, total, jobs, seen = 0, None, [], set()
    http.partial_jobs = jobs
    http.partial_metadata = {}
    http.seen_count = 0
    http.query_seen = set()
    http.progress_source = base + "/api/pcsx/search"
    while total is None or offset < total:
        source = base + "/api/pcsx/search?" + urlencode(
            {"domain": company.board, "query": query, "location": "India", "start": offset,
             "sort_by": "timestamp"})
        data = http.json(source).get("data", {})
        if data.get("sortBy") != "timestamp":
            raise SourceError("Eightfold stable posting-date sort was not honored")
        rows = data.get("positions")
        if not isinstance(rows, list) or not isinstance(data.get("count"), int):
            raise SourceError("Eightfold public search schema changed")
        if total is not None and total != data["count"]:
            raise SourceError("Eightfold search count changed during pagination")
        total = data["count"]
        http.enumerated = total
        if not rows and offset < total:
            raise SourceError("Eightfold pagination ended early")
        if rows and all(row["id"] in seen for row in rows):
            raise SourceError("Eightfold repeated page")
        for row in rows:
            if row["id"] in seen:
                continue
            seen.add(row["id"])
            http.query_seen = seen
            http.seen_count = len(seen)
            if not potential_role(row["name"], company.name) or OTHER_LEVEL.search(row["name"]):
                continue
            detail_url = base + "/api/pcsx/position_details?" + urlencode(
                {"position_id": row["id"], "domain": company.board, "hl": "en"})
            cache = getattr(http, "position_cache", {})
            detail = cache.get(row["id"])
            if detail is None:
                detail = http.json(detail_url).get("data", {})
                cache[row["id"]] = detail
            identifier = detail.get("displayJobId") or detail.get("atsJobId")
            if not identifier or detail.get("id") != row["id"]:
                raise SourceError("Eightfold public detail identity mismatch")
            employment = detail.get("efcustomTextEmploymentType") or detail.get("efcustomTextTimeType")
            if isinstance(employment, list):
                employment = "; ".join(employment) or None
            posted = detail.get("postedTs")
            if posted is not None:
                if not isinstance(posted, (int, float)) or isinstance(posted, bool):
                    raise SourceError("Eightfold posting timestamp is not numeric")
                try:
                    posted = datetime.fromtimestamp(posted, timezone.utc).isoformat()
                except (OverflowError, ValueError, OSError) as exc:
                    raise SourceError("Eightfold posting timestamp is invalid") from exc
            jobs.append(Job(company.name, str(identifier), detail["name"],
                            canonical(detail["publicUrl"]), "; ".join(detail.get("locations", [])),
                            text(detail.get("jobDescription", "")), employment=employment,
                            posted=posted, arrangement=detail.get("workLocationOption"),
                            source_kind="eightfold", verification_url=detail_url))
            http.partial_metadata[str(identifier)] = {"data": detail}
        offset += len(rows)
        if total > 20000:
            raise SourceError("Eightfold pagination safety limit reached")
    if len(seen) != total:
        raise SourceError("Eightfold listing count mismatch")
    return jobs, base + "/api/pcsx/search"


def microsoft_queries(company, http):
    jobs, identifiers, observed = [], set(), set()
    metadata = {}
    http.position_cache = {}
    for query in SEARCH_TERMS:
        try:
            rows, source = eightfold(company, http, query)
        except SourceError:
            http.partial_metadata = dict(metadata, **getattr(http, "partial_metadata", {}))
            http.partial_jobs = jobs + [j for j in getattr(http, "partial_jobs", [])
                                        if j.job_id not in identifiers]
            http.seen_count = len(observed | getattr(http, "query_seen", set()))
            raise
        observed.update(getattr(http, "query_seen", set()))
        metadata.update(getattr(http, "partial_metadata", {}))
        for job in rows:
            if job.job_id not in identifiers:
                identifiers.add(job.job_id)
                jobs.append(job)
    http.enumerated = len(observed)
    return jobs, source


def enrich_employment(job, http):
    final, raw = application_page(job, http)
    http.allowed(final)
    if (canonical(final) != canonical(job.url) and job.source_kind != "greenhouse") or not still_open(raw):
        return final, raw
    for script in Page(raw).scripts:
        for posting in job_postings(script):
            detail = structured_job(http.company, posting, final, job)
            if detail.job_id == job.job_id and detail.title == job.title and detail.employment:
                job.employment = detail.employment
                if detail.location:
                    job.location, job.country = detail.location, detail.country
                if detail.description:
                    job.description = detail.description
    return final, raw


def json_objects(value):
    if isinstance(value, dict):
        yield value
        for child in value.values():
            yield from json_objects(child)
    elif isinstance(value, list):
        for child in value:
            yield from json_objects(child)


def embedded_json(raw, page):
    yield from page.json_scripts
    # Decode JSON strings passed to JSON.parse; never execute page JavaScript.
    decoder = json.JSONDecoder()
    for match in re.finditer(r'JSON\.parse\(\s*(?=")', raw):
        try:
            encoded, _ = decoder.raw_decode(raw, match.end())
            yield json.loads(encoded)
        except (json.JSONDecodeError, TypeError):
            continue


def apple(company, http):
    jobs, seen, offset, total = [], set(), 1, None
    http.partial_jobs, http.seen_count, http.progress_source = jobs, 0, company.career_url
    while total is None or len(seen) < total:
        parts = urlsplit(company.career_url)
        query = [(k, v) for k, v in parse_qsl(parts.query) if k != "page"] + [("page", str(offset))]
        url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))
        final, raw = http.get(url)
        page = Page(raw)
        matches = [obj for data in embedded_json(raw, page) for obj in json_objects(data)
                   if isinstance(obj.get("searchResults"), list) and isinstance(obj.get("totalRecords"), int)]
        if len(matches) != 1:
            raise SourceError("Apple public search bootstrap schema changed")
        data = matches[0]
        if total is not None and data["totalRecords"] != total:
            raise SourceError("Apple search count changed during pagination")
        total = data["totalRecords"]
        http.enumerated = total
        rows = data["searchResults"]
        if not rows and len(seen) < total:
            raise SourceError("Apple pagination ended early")
        for row in rows:
            if row["id"] in seen:
                raise SourceError("Apple repeated page; page parameter did not advance")
            seen.add(row["id"])
            http.seen_count = len(seen)
            requisition = str(row.get("reqId") or row["positionId"])
            identifier = str(row["positionId"]) if requisition.startswith("PIPE-") else requisition
            paths = [link for link, _ in page.anchor_links
                     if re.search(r"/details/" + re.escape(identifier) + r"/", link)
                     and "/locationPicker" not in link]
            if not paths:
                raise SourceError("Apple result missing its official detail URL")
            locations = row.get("locations") or row.get("location") or []
            if isinstance(locations, dict):
                locations = [locations]
            countries = [loc.get("countryID", "").removeprefix("iso-country-") for loc in locations]
            jobs.append(Job(company.name, identifier, row["postingTitle"], canonical(urljoin(final, paths[0])),
                            "; ".join(loc.get("name", "") for loc in locations),
                            text(row.get("jobSummary", "")), employment=row.get("employmentType"),
                            posted=row.get("postDateInGMT") or row.get("postingDate"),
                            country=countries[0] if countries and len(set(countries)) == 1 else None))
        offset += 1
        if offset > 100 or total > 20000:
            raise SourceError("Apple pagination safety limit reached")
    if len(seen) != total:
        raise SourceError("Apple listing count mismatch")
    return jobs, company.career_url


def atlassian(company, http):
    final, raw = http.get(company.career_url)
    page = Page(raw)
    counts = re.findall(r"\b(\d+)\s+jobs\b", text(raw))
    if len(set(counts)) != 1:
        raise SourceError("Atlassian total listing count unavailable or ambiguous")
    total = int(counts[0])
    links = {}
    for link, title in page.anchor_links:
        identifier = re.search(r"/company/careers/details/(\d+)(?:[/?]|$)", link)
        if identifier and title:
            links[identifier.group(1)] = (canonical(urljoin(final, link)), title)
    if len(links) != total:
        raise SourceError("Atlassian rendered listing count does not match all detail links")
    http.enumerated = total
    jobs = []
    http.partial_jobs, http.seen_count, http.progress_source = jobs, total, final
    for identifier, (url, title) in links.items():
        job = Job(company.name, identifier, title, url, "", "")
        if potential_role(title):
            detail_url, detail_raw = http.get(url)
            detail_page = Page(detail_raw)
            structured = [value for script in detail_page.scripts for value in job_postings(script)]
            if structured:
                matched = [structured_job(company, value, detail_url) for value in structured]
                job = next((j for j in matched if j.job_id == identifier), job)
            else:
                job.description = text(detail_raw)
                metadata = [value.split(" | ") for heading, value in detail_page.heading_details
                            if heading == title and len(value.split(" | ")) >= 2]
                if metadata:
                    values = metadata[0][1:]
                    employment = [v for v in values if re.fullmatch(
                        r"(?:full|part)[- ]time|contract|temporary", v, re.I)]
                    job.employment = "; ".join(employment) or None
                    job.location = "; ".join(v for v in values if v not in employment)
                    job.arrangement = "Remote" if "Remote" in job.location else None
        jobs.append(job)
    return jobs, final


def amazon(company, http):
    base = "https://www.amazon.jobs/en/search.json"
    offset, total, jobs, seen = 0, None, [], set()
    while total is None or offset < total:
        url = base + "?country=IND&result_limit=100&offset=" + str(offset)
        data = http.json(url)
        rows = data.get("jobs")
        if data.get("error") or not isinstance(rows, list) or not isinstance(data.get("hits"), int):
            raise SourceError("Amazon search error/schema changed")
        if data["hits"] >= 10000:
            raise SourceError("Amazon search reports capped 10000 hits; complete enumeration unverified")
        if total is not None and total != data["hits"]:
            raise SourceError("Amazon search changed during pagination")
        total = data["hits"]
        if not rows and offset < total:
            raise SourceError("Amazon pagination ended early")
        for row in rows:
            identifier = str(row.get("id_icims") or row["id"])
            if identifier in seen:
                raise SourceError("Amazon repeated page")
            seen.add(identifier)
            path = row.get("job_path")
            if not path:
                raise SourceError("Amazon result missing official detail URL")
            jobs.append(Job(company.name, identifier, row["title"], canonical(urljoin(base, path)),
                            row.get("location") or "", text((row.get("description") or "") +
                                " Basic Qualifications: " + (row.get("basic_qualifications") or "") +
                                " Preferred Qualifications: " + (row.get("preferred_qualifications") or "")),
                            employment=row.get("job_schedule_type"), posted=row.get("posted_date"),
                            updated=row.get("updated_time"), country=row.get("country_code"),
                            required_qualifications=text(row.get("basic_qualifications"))
                            if row.get("basic_qualifications") is not None else None))
        offset += len(rows)
    return jobs, base


def smartrecruiters(company, http, board):
    base = "https://api.smartrecruiters.com/v1/companies/" + quote(board, safe="") + "/postings"
    offset, total, jobs, ids = 0, None, [], set()
    while total is None or offset < total:
        data = http.json(base + "?country=in&limit=100&offset=" + str(offset))
        rows = data.get("content")
        if not isinstance(rows, list) or not isinstance(data.get("totalFound"), int):
            raise SourceError("SmartRecruiters schema changed")
        if total is not None and data["totalFound"] != total:
            raise SourceError("SmartRecruiters listing changed during pagination")
        total = data["totalFound"]
        http.enumerated = total
        if not rows and offset < total:
            raise SourceError("SmartRecruiters pagination ended early")
        for row in rows:
            if row.get("location", {}).get("country", "in").lower() != "in":
                raise SourceError("SmartRecruiters ignored the India country filter")
            if row["id"] in ids:
                raise SourceError("SmartRecruiters repeated page")
            ids.add(row["id"])
            if row.get("company", {}).get("identifier", "").lower() != board.lower():
                raise SourceError("SmartRecruiters employer identity mismatch")
            if not potential_role(row["name"], company.name):
                continue
            detail = http.json(row["ref"])
            if detail.get("active") is not True or detail.get("visibility") != "PUBLIC":
                continue
            location = detail.get("location", {})
            sections = detail.get("jobAd", {}).get("sections", {})
            description = " ".join(text(section.get("text", "")) for section in sections.values())
            jobs.append(Job(
                company.name, str(detail["id"]), detail["name"], canonical(detail["postingUrl"]),
                location.get("fullLocation", location.get("city", "")), description,
                employment=detail.get("typeOfEmployment", {}).get("label"),
                posted=detail.get("releasedDate"), country=location.get("country"),
                level=detail.get("experienceLevel", {}).get("label"),
                arrangement="Hybrid" if location.get("hybrid") else
                "Remote" if location.get("remote") else None,
                source_kind="smartrecruiters", verification_url=row["ref"]))
        offset += len(rows)
        if total > 20000:
            raise SourceError("SmartRecruiters pagination safety limit reached")
    return jobs, base + "?country=in"


def portal(company, http, max_pages):
    final, raw = http.get(company.career_url)
    if company.name == "Confluent" and urlsplit(final).hostname == "www.ibm.com":
        raise SourceError("Official redirect reaches IBM; a verified Confluent-specific inventory is unavailable",
                          "company_feed_unavailable")
    if company.name == "Zomato" and urlsplit(final).hostname in ("www.eternal.com", "eternal.com"):
        if re.search(r"only accept applications through employee referrals", text(raw), re.I):
            raise SourceError("Official Eternal careers page accepts employee referrals only; "
                              "no public Zomato requisition inventory is published",
                              "company_feed_unavailable")
        raise SourceError("Official redirect reaches Eternal's hiring page; a verified Zomato inventory is unavailable",
                          "company_feed_unavailable")
    if re.search(r"/404(?:[/?]|$)|/not-found(?:[/?]|$)", urlsplit(final).path):
        raise SourceError("Official careers page returned a soft 404", "portal_unavailable")
    initial = Page(raw)
    if "paginationLabel" in raw and "jobTitle-link" in raw:
        from .successfactors import inventory
        return (*inventory(company, http, final, (final, raw)), True, [])
    initial_base = urljoin(final, initial.base or final)
    http.allowed(initial_base)
    links = [urljoin(initial_base, link) for link in initial.links]
    # Follow only tenant board links explicitly published by the employer.
    for link in sorted(set(links)):
        parts = urlsplit(link)
        if parts.hostname in ("boards.greenhouse.io", "job-boards.greenhouse.io",
                              "job-boards.eu.greenhouse.io") and parts.path.strip("/"):
            return (*greenhouse(company, http, parts.path.strip("/").split("/")[0]), True, [])
        if parts.hostname == "jobs.lever.co" and parts.path.strip("/"):
            return (*lever(company, http, parts.path.strip("/").split("/")[0]), True, [])
        if parts.hostname == "jobs.ashbyhq.com" and parts.path.strip("/"):
            return (*ashby(company, http, parts.path.strip("/").split("/")[0]), True, [])
        if parts.hostname in ("careers.smartrecruiters.com", "jobs.smartrecruiters.com") and parts.path.strip("/"):
            return (*smartrecruiters(company, http, parts.path.strip("/").split("/")[0]), True, [])
    if urlsplit(final).hostname.endswith(".myworkdayjobs.com"):
        return (*workday(company, http, final), True, [])
    jobs, visited, queue, errors = [], set(), [(final, raw)], []
    seed_host = urlsplit(final).hostname
    while queue and len(visited) < max_pages:
        url, content = queue.pop(0)
        if url in visited:
            continue
        visited.add(url)
        try:
            if content is None:
                _, content = http.get(url)
            page = Page(content)
            if "paginationLabel" in content and "jobTitle-link" in content:
                from .successfactors import inventory
                return (*inventory(company, http, url, (url, content)), True, [])
            page_base = urljoin(url, page.base or url)
            http.allowed(page_base)
            for script in page.scripts:
                for posting in job_postings(script):
                    job = structured_job(company, posting, url)
                    if posting.get("validThrough") and expired(posting["validThrough"]):
                        job.rejection = "Application deadline passed"
                    jobs.append(job)
            for link in page.links:
                target = urljoin(page_base, link)
                parts = urlsplit(target)
                if (parts.hostname == seed_host and parts.scheme == "https"
                        and re.search(r"/(?:jobs?|positions?|careers|details|job-detail|search)[/?-]"
                                      r"|/go/[^/]*[Ii]ndia[^/]*/\d+/", parts.path + "/")
                        and target not in visited and not any(target == item[0] for item in queue)):
                    queue.append((target, None))
        except (SourceError, KeyError, TypeError, ValueError, AttributeError) as exc:
            errors.append("{}: {}".format(url, exc))
    errors.append("Generic HTML/JSON-LD discovery cannot prove complete listing coverage"
                  + ("; page limit reached" if queue else ""))
    return jobs, final, False, errors


class TalentBrewPage(Page):
    def __init__(self, raw):
        self.results = {}
        self.india = None
        self.job_links = []
        super().__init__(raw)

    def handle_starttag(self, tag, attrs):
        values = dict(attrs)
        if values.get("id") == "search-results":
            self.results = values
        if (tag == "input" and values.get("data-display") == "India"
                and values.get("data-facet-type") == "2"):
            self.india = values
        if tag == "a" and "sr-item" in values.get("class", "").split():
            self.job_links.append((values["data-job-id"], values["href"],
                                   values.get("data-ui_object_detail") or values.get("data-ui-object-detail")))
        super().handle_starttag(tag, attrs)


def talentbrew(company, http):
    base = "https://" + urlsplit(company.career_url).netloc
    _, raw = http.get(company.career_url)
    page = TalentBrewPage(raw)
    if not page.india or not page.results.get("data-ajax-post-url"):
        raise SourceError("TalentBrew published India country facet/search endpoint unavailable")
    endpoint = urljoin(base, page.results["data-ajax-post-url"])
    facet = page.india
    jobs, seen, total, number = [], set(), None, 1
    http.partial_jobs, http.application_cache = jobs, {}
    http.progress_source, http.seen_count = endpoint, 0
    while True:
        payload = {"Keywords": "", "Location": "", "CurrentPage": number, "RecordsPerPage": 15,
                   "SearchType": int(page.results["data-search-type"]), "SortCriteria": 1,
                   "SortDirection": 1, "SearchResultsModuleName": page.results["data-search-results-module-name"],
                   "RefinedKeywords": [], "FacetFilters": [{
                       "ID": facet["data-id"], "FacetType": 2, "Count": int(facet["data-count"]),
                       "Display": "India", "IsApplied": True, "FieldName": ""}]}
        response = http.json(endpoint, payload)
        page = TalentBrewPage(response["results"])
        count = int(page.results["data-total-job-results"])
        pages = int(page.results["data-total-pages"])
        if number == 1 and count != int(facet["data-count"]):
            raise SourceError("TalentBrew country facet total/filter mismatch")
        if (total is not None and count != total) or int(page.results["data-current-page"]) != number:
            raise SourceError("TalentBrew total/page changed during enumeration")
        total = count
        if total > 5000 or pages > 100:
            raise SourceError("TalentBrew inventory exceeds safety limit")
        http.enumerated = total
        if not page.job_links and len(seen) < total:
            raise SourceError("TalentBrew pagination ended early")
        for identifier, link, title in page.job_links:
            if identifier in seen:
                raise SourceError("TalentBrew repeated job/page")
            seen.add(identifier)
            http.seen_count = len(seen)
            if not title:
                raise SourceError("TalentBrew exact listing title unavailable")
            if not potential_role(title, company.name):
                continue
            url = urljoin(base, link)
            final, content = http.get(url)
            records = [structured_job(company, value, final) for script in Page(content).scripts
                       for value in job_postings(script)]
            matches = [j for j in records if j.job_id == identifier and j.title == text(title)]
            if len(matches) != 1 or canonical(final) != canonical(url):
                raise SourceError("TalentBrew listing/detail identity mismatch")
            job = matches[0]
            if (job.country or "").upper() not in ("IN", "IND", "INDIA"):
                raise SourceError("TalentBrew India country filter returned foreign/unknown country")
            job.source_kind = "talentbrew"
            http.application_cache[job.job_id] = (final, content)
            jobs.append(job)
        if number >= pages:
            break
        number += 1
    if len(seen) != total:
        raise SourceError("TalentBrew unique listing count mismatch")
    return jobs, endpoint


def stated_experience(minimum, maximum):
    if minimum is None:
        return None
    if type(minimum) not in (int, float) or minimum < 0 or minimum % 1 != 0:
        raise SourceError("Published minimum experience is not a nonnegative integer")
    minimum = int(minimum)
    if maximum is not None:
        if type(maximum) not in (int, float) or maximum < minimum or maximum % 1 != 0:
            raise SourceError("Published experience range is invalid")
        maximum = int(maximum)
        return "{} to {} years of professional experience".format(minimum, maximum)
    return "Minimum {} years of professional experience".format(minimum)


def sharechat(company, http):
    endpoint = "https://sharechat.com/api/careersList"
    jobs, seen, tokens, total, token = [], set(), set(), None, None
    http.partial_jobs, http.progress_source, http.seen_count = jobs, endpoint, 0
    while True:
        params = {"limit": 100}
        if token:
            params["offsetToken"] = token
        data = http.json(endpoint + "?" + urlencode(params))["data"]
        rows = [row for group in data["careersList"] for row in group["data"]]
        count = data["count"]
        if type(count) is not int or count < 0 or count > 10000:
            raise SourceError("ShareChat inventory count invalid")
        if total is not None and count != total:
            raise SourceError("ShareChat inventory total changed")
        total = count
        http.enumerated = total
        for row in rows:
            identifier = str(row["requisitionId"])
            if identifier in seen:
                raise SourceError("ShareChat repeated requisition/page")
            seen.add(identifier)
            http.seen_count = len(seen)
            context = {"pageType": "jd", "cvSource": "careers", "reqId": row["requisitionId"],
                       "requester": {"id": "", "code": "", "name": ""}, "page": "careers",
                       "bufilter": -1, "customFields": {}}
            encoded = base64.b64encode(json.dumps(context, separators=(",", ":")).encode()).decode()
            url = "https://sharechat.mynexthire.com/employer/jobs?" + urlencode({"src": "careers", "p": encoded})
            jobs.append(Job(company.name, identifier, row["requisitionTitle"], url,
                            "; ".join(row["officeLocationNames"]), text(row.get("jobDescription") or ""),
                            employment=row.get("employmentType"),
                            required_qualifications=stated_experience(row.get("yrsOfExpMin"), row.get("yrsOfExpMax")),
                            source_kind="sharechat",
                            verification_url="https://sharechat.prod.us1.mynexthire.io/d17/careers/requisition/object"))
        if data.get("hasNext") is False:
            break
        if data.get("hasNext") is not True:
            raise SourceError("ShareChat terminal pagination flag unavailable")
        token = data.get("offsetToken")
        if not isinstance(token, str) or not token or token in tokens or not rows or len(tokens) >= 100:
            raise SourceError("ShareChat pagination token/progress invalid")
        tokens.add(token)
    if len(seen) != total:
        raise SourceError("ShareChat unique listing count mismatch")
    return jobs, endpoint


def hydrated_data(raw, key):
    match = re.search(r"AF_initDataCallback\(\{key:\s*['\"]" + re.escape(key)
                      + r"['\"],.{0,100}?data:", raw)
    if not match:
        raise SourceError("Google public hydrated data unavailable: " + key)
    try:
        return json.JSONDecoder().raw_decode(raw[match.end():].lstrip())[0]
    except json.JSONDecodeError as exc:
        raise SourceError("Google public hydrated data is not JSON") from exc


def google(company, http):
    jobs, seen, visited, total = [], set(), set(), None
    url = company.career_url
    http.partial_jobs, http.discovery_errors = jobs, []
    http.progress_source, http.seen_count = url, 0
    missing_employment = 0
    while True:
        if url in visited or len(visited) >= 100:
            raise SourceError("Google repeated page or pagination safety limit")
        visited.add(url)
        final, raw = http.get(url)
        page = Page(raw)
        data = hydrated_data(raw, "ds:1")
        if (not isinstance(data, list) or len(data) < 4 or type(data[2]) is not int
                or not isinstance(data[0], list) or not 0 <= data[2] <= 2000):
            raise SourceError("Google hydrated search schema/count changed")
        if total is not None and total != data[2]:
            raise SourceError("Google inventory total changed")
        total = data[2]
        http.enumerated = total
        base = urljoin(final, page.base or final)
        links = {}
        for link in page.links:
            target = urljoin(base, link)
            identity = re.search(r"/jobs/results/(\d+)(?:[-/]|$)", urlsplit(target).path)
            if identity:
                links[identity.group(1)] = target
        for row in data[0]:
            if not isinstance(row, list) or len(row) < 11 or not isinstance(row[0], str):
                raise SourceError("Google hydrated job schema changed")
            identifier, title = row[:2]
            if identifier in seen or identifier not in links:
                raise SourceError("Google repeated ID or published detail link unavailable")
            seen.add(identifier)
            http.seen_count = len(seen)
            description = " ".join(text(row[i][1]) for i in (10, 3, 4)
                                   if isinstance(row[i], list) and len(row[i]) > 1 and row[i][1])
            locations = row[9]
            countries = {location[5] for location in locations if len(location) > 5}
            required = (text(row[19][1]) if len(row) > 19 and isinstance(row[19], list)
                        and len(row[19]) > 1 else None)
            job = Job(company.name, identifier, title, canonical(links[identifier]),
                      "; ".join(location[0] for location in locations), description,
                      country=next(iter(countries)) if len(countries) == 1 else None,
                      required_qualifications=required, source_kind="google")
            if admissible(job):
                job.rejection = None
            if job.rejection == "Full-time employment unavailable":
                missing_employment += 1
            jobs.append(job)
        if len(seen) == total:
            break
        if not data[0] or len(seen) > total:
            raise SourceError("Google unique count mismatch or early end")
        number = int(dict(parse_qsl(urlsplit(url).query)).get("page", "1")) + 1
        following = {urljoin(base, link) for link in page.links
                     if urlsplit(urljoin(base, link)).path.rstrip("/") == urlsplit(company.career_url).path.rstrip("/")
                     and dict(parse_qsl(urlsplit(link).query)).get("page") == str(number)
                     and dict(parse_qsl(urlsplit(link).query)).get("location") == "India"}
        if len(following) != 1:
            raise SourceError("Google published next page unavailable before total reached")
        url = following.pop()
    if missing_employment:
        http.discovery_failure_kind = "source_metadata_unavailable"
        http.discovery_errors.append(
            "Google India inventory fully enumerated, but {} otherwise-in-scope roles have no explicit "
            "full-time employment field/filter; numeric employment enums and timestamps were not inferred"
            .format(missing_employment))
    return jobs, company.career_url


def oracle(company, http):
    if not company.board or len(company.trusted_hosts) != 1:
        raise SourceError("Oracle verified tenant/site configuration unavailable")
    api = "https://" + company.trusted_hosts[0]
    final = company.career_url
    http.allowed(api)
    endpoint = api + "/hcmRestApi/resources/latest/recruitingCEJobRequisitions"
    def search(offset, facet=None):
        params = "siteNumber={},facetsList={},limit={},offset={}".format(
            company.board, "NONE" if facet else "LOCATIONS", 100 if facet else 25, offset)
        if facet:
            params += ",selectedLocationsFacet=" + str(facet) + ",sortBy=POSTING_DATES_DESC"
        data = http.json(endpoint + "?" + urlencode({
            "onlyData": "true", "expand": "requisitionList.secondaryLocations", "finder": "findReqs;" + params}))
        if len(data.get("items", [])) != 1:
            raise SourceError("Oracle search response container changed")
        return data["items"][0]
    initial = search(0)
    facets = [f for f in initial.get("locationsFacet", []) if f.get("Name") == "India"]
    if len(facets) != 1:
        raise SourceError("Oracle explicit India location facet unavailable")
    facet = facets[0]
    jobs, seen, offset, total, missing_employment = [], set(), 0, None, 0
    http.partial_jobs, http.discovery_errors = jobs, []
    http.progress_source, http.seen_count = endpoint, 0
    while total is None or offset < total:
        data = search(offset, facet["Id"])
        count = data["TotalJobsCount"]
        if (type(count) is not int or count < 0 or count > 10000
                or data.get("SiteNumber") != company.board
                or str(data.get("SelectedLocationsFacet")) != str(facet["Id"])
                or data.get("Offset") != offset or data.get("SortBy") != "POSTING_DATES_DESC"):
            raise SourceError("Oracle India filter/site/offset/sort contract mismatch")
        if (total is not None and total != count) or (total is None and count != facet["TotalCount"]):
            raise SourceError("Oracle India inventory total changed")
        total = count
        http.enumerated = total
        rows = data.get("requisitionList")
        if not isinstance(rows, list) or (not rows and offset < total):
            raise SourceError("Oracle pagination schema changed or ended early")
        for row in rows:
            identifier = row["Id"]
            if not isinstance(identifier, str) or not identifier.isdigit() or identifier in seen:
                raise SourceError("Oracle invalid/repeated requisition ID")
            seen.add(identifier)
            http.seen_count = len(seen)
            if not potential_role(row["Title"], company.name) or OTHER_LEVEL.search(row["Title"]):
                continue
            detail_url = api + "/hcmRestApi/resources/latest/recruitingCEJobRequisitionDetails?" + urlencode({
                "expand": "all", "onlyData": "true",
                "finder": 'ById;Id="' + identifier + '",siteNumber=' + company.board})
            records = http.json(detail_url).get("items", [])
            if len(records) != 1 or records[0].get("Id") != identifier or records[0].get("Title") != row["Title"]:
                raise SourceError("Oracle listed/detail identity mismatch")
            detail = records[0]
            description = " ".join(text(detail.get(k) or "") for k in (
                "ExternalDescriptionStr", "ExternalQualificationsStr", "ExternalResponsibilitiesStr"))
            locations = [detail["PrimaryLocation"]] + [p["Name"] for p in detail.get("secondaryLocations", [])]
            job = Job(company.name, identifier, detail["Title"],
                      canonical(final.rstrip("/") + "/job/" + identifier), "; ".join(locations), description,
                      employment=detail.get("JobSchedule"), posted=detail.get("ExternalPostedStartDate"),
                      country=detail.get("PrimaryLocationCountry"), source_kind="oracle")
            if admissible(job):
                job.rejection = None
            if detail.get("ExternalPostedEndDate") and expired(detail["ExternalPostedEndDate"]):
                job.rejection = "Application deadline passed"
            elif job.rejection == "Full-time employment unavailable":
                missing_employment += 1
            jobs.append(job)
        offset += len(rows)
    if len(seen) != total:
        raise SourceError("Oracle unique listing count mismatch")
    if missing_employment:
        http.discovery_failure_kind = "source_metadata_unavailable"
        http.discovery_errors.append(
            "Oracle India inventory fully enumerated, but {} otherwise-in-scope detail records expose "
            "JobSchedule=null/unavailable and no explicit full-time statement; employment was not inferred"
            .format(missing_employment))
    return jobs, endpoint


def collect(company: Company, timeout=20, max_pages=100, http=None) -> Coverage:
    http = http or Http(company, timeout)
    coverage = Coverage(company.name, "failed", company.career_url)
    if company.name == "Microsoft":
        coverage.scope = "targeted_keyword_queries"
    elif company.kind == "ibm_keyword":
        coverage.scope = "employer_published_keyword_query"
    elif company.additional_urls:
        coverage.scope = "multiple_verified_inventories"
    elif company.kind in ("smartrecruiters", "talentbrew", "goldman", "jibe", "ibm", "njoyn",
                          "globallogic"):
        coverage.scope = "india_country_filter"
    elif company.kind in ("google", "oracle"):
        coverage.scope = "india_location_query" if company.kind == "google" else "india_location_facet"
    elif company.kind == "eightfold_apply":
        coverage.scope = "india_location_query"
    elif company.kind == "sensehq":
        coverage.scope = "india_department_with_verified_job_locations"
    elif company.kind in ("capgemini", "publicis_sapient", "successfactors"):
        coverage.scope = "india_country_filter"
    elif company.kind == "thoughtworks":
        coverage.scope = "published_array_without_total"
    elif company.kind == "quadeye":
        coverage.scope = "published_proxy_without_total"
    elif company.kind == "juspay":
        coverage.scope = "published_global_flag_feed"
    try:
        if company.kind == "greenhouse":
            jobs, source = greenhouse(company, http, company.board)
            complete, errors = True, []
        elif company.kind == "amazon":
            jobs, source = amazon(company, http)
            complete, errors = True, []
        elif company.kind == "smartrecruiters":
            jobs, source = smartrecruiters(company, http, company.board)
            complete, errors = True, []
        elif company.kind == "workday":
            jobs, source = workday(company, http, company.career_url)
            complete, errors = True, []
        elif company.kind == "eightfold":
            jobs, source = microsoft_queries(company, http) if company.name == "Microsoft" else eightfold(company, http)
            complete = company.name != "Microsoft"
            errors = [] if complete else ["Targeted Data Engineering keyword searches are not a full India inventory"]
        elif company.kind == "eightfold_apply":
            from .eightfold_apply import collect_inventory
            jobs, source = collect_inventory(company, http)
            complete, errors = True, []
        elif company.kind in ("capgemini", "publicis_sapient", "thoughtworks"):
            from .services_inventories import READERS
            jobs, source = READERS[company.kind](company, http)
            complete, errors = True, []
        elif company.kind == "lever":
            jobs, source = lever(company, http, company.board)
            complete, errors = True, []
        elif company.kind == "ashby":
            jobs, source = ashby(company, http, company.board)
            complete, errors = True, []
        elif company.kind == "apple":
            jobs, source = apple(company, http)
            complete, errors = True, []
        elif company.kind == "atlassian":
            jobs, source = atlassian(company, http)
            complete, errors = True, []
        elif company.kind == "talentbrew":
            jobs, source = talentbrew(company, http)
            complete, errors = True, []
        elif company.kind == "sharechat":
            jobs, source = sharechat(company, http)
            complete, errors = True, []
        elif company.kind == "google":
            jobs, source = google(company, http)
            complete, errors = True, []
        elif company.kind == "oracle":
            jobs, source = oracle(company, http)
            complete, errors = True, []
        elif company.kind == "successfactors":
            from .successfactors import inventory
            jobs, source = inventory(company, http)
            complete, errors = True, []
        elif company.kind == "avature":
            from .avature import inventory
            jobs, source = inventory(company, http)
            complete, errors = True, []
        elif company.kind == "sensehq":
            from .sensehq import inventory
            jobs, source = inventory(company, http)
            complete, errors = True, []
        elif company.kind == "njoyn":
            from .njoyn import inventory
            jobs, source = inventory(company, http)
            complete, errors = True, []
        elif company.kind == "globallogic":
            from .globallogic import inventory
            jobs, source = inventory(company, http)
            complete, errors = True, []
        elif company.kind in ("goldman", "jibe", "kula", "deshaw", "quadeye", "optiver", "juspay",
                              "ibm_keyword", "ibm"):
            from .official_inventories import READERS
            jobs, source = READERS[company.kind](company, http)
            complete, errors = True, []
        else:
            jobs, source, complete, errors = portal(company, http, max_pages)
            if not complete:
                coverage.scope = "generic_discovery"
        # A page bound, keyword union or interrupted search is not an inventory total.
        if complete and not getattr(http, "discovery_errors", []):
            coverage.inventory_count = getattr(http, "enumerated", len(jobs))
        errors.extend(getattr(http, "discovery_errors", []))
        if getattr(http, "discovery_errors", []):
            complete = False
            coverage.failure_kind = getattr(http, "discovery_failure_kind", "source_record_unavailable")
        coverage.source, coverage.errors = source, errors
        unique = {}
        urls = {}
        for job in jobs:
            http.allowed(job.url)
            if job.url in urls and urls[job.url] != job.job_id:
                raise SourceError("Conflicting IDs for the same canonical application URL")
            urls[job.url] = job.job_id
            if job.job_id in unique and unique[job.job_id].title != job.title:
                raise SourceError("Conflicting titles for the same official job ID")
            unique.setdefault(job.job_id, job)
        coverage.jobs = list(unique.values())
        coverage.seen = getattr(http, "enumerated", len(coverage.jobs))
        for job in coverage.jobs:
            if job.rejection:
                continue
            # Screen first, but never admit without a fresh live application check.
            try:
                cached_page = getattr(http, "application_cache", {}).get(job.job_id)
                candidate = admissible(job)
                if not candidate and job.rejection == "Full-time employment unavailable" and not job.employment:
                    cached_page = enrich_employment(job, http)
                    candidate = admissible(job)
                if not candidate:
                    continue
                job.verified = verify(job, http, cached_page)
                if not job.verified:
                    coverage.errors.append("Application acceptance unverified: " + job.url)
                    coverage.failure_kind = "application_verification_error"
                    complete = False
                if evaluate(job):
                    coverage.eligible += 1
                elif job.verified and job.tier == "needs_review":
                    coverage.needs_review += 1
            except (SourceError, KeyError, TypeError, ValueError, AttributeError) as exc:
                job.rejection = "Application verification failed"
                coverage.failure_kind = "application_verification_error"
                coverage.errors.append("{}: {}".format(job.url, exc))
                complete = False
        coverage.status = "complete" if complete else "incomplete"
        if not complete and not coverage.failure_kind:
            coverage.failure_kind = "incomplete_enumeration"
    except (SourceError, KeyError, TypeError, ValueError, AttributeError) as exc:
        coverage.errors.append(str(exc))
        coverage.failure_kind = getattr(exc, "kind", "parser_or_query_error")
        if getattr(http, "seen_count", 0):
            coverage.status = "incomplete"
            coverage.seen = http.seen_count
            coverage.source = http.progress_source
            coverage.jobs = getattr(http, "partial_jobs", [])
            for job in coverage.jobs:
                job.verified = False
                metadata = getattr(http, "partial_metadata", {}).get(job.job_id)
                if job.source_kind == "eightfold" and metadata and admissible(job):
                    try:
                        # Reuse the detail response from this run; do not hit a throttled API again.
                        job.verified = verify(job, http, fresh_metadata=metadata)
                    except (SourceError, KeyError, TypeError, ValueError, AttributeError) as detail_error:
                        coverage.errors.append("{}: {}".format(job.url, detail_error))
                        job.rejection = "Application verification failed"
                        if getattr(detail_error, "kind", None) == "source_rate_limited":
                            break
                    if evaluate(job):
                        coverage.eligible += 1
                    elif job.verified and job.tier == "needs_review":
                        coverage.needs_review += 1
                else:
                    evaluate(job)
    return coverage
