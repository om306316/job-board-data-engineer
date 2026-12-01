"""Observed SAP Recruiting Marketing HTML inventories and semantic job details."""
import re
from datetime import datetime, timezone
from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlsplit

from .eligibility import OTHER_LEVEL, potential_role
from .models import Job, canonical, text
from .sources import Page, SourceError, admissible, expired, still_open


class SapPage(HTMLParser):
    def __init__(self, raw):
        super().__init__(convert_charrefs=True)
        self.stack = []
        self.rows = []
        self.anchor = None
        self.anchor_text = []
        self.fields = {}
        self.locations = []
        self.countries = []
        self.description = []
        self.title = []
        self.apply_ids = set()
        self.job_scopes = 0
        self.feed(raw)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        prop = attrs.get("itemprop")
        if attrs.get("itemtype") in ("http://schema.org/JobPosting", "https://schema.org/JobPosting"):
            self.job_scopes += 1
            prop = "__job__"
        classes = attrs.get("class", "").split()
        if tag == "a":
            href = attrs.get("href", "")
            if "jobTitle-link" in classes:
                self.anchor, self.anchor_text = href, []
            match = re.fullmatch(r"/talentcommunity/apply/(\d+)/?", urlsplit(href).path)
            if match:
                self.apply_ids.add(match[1])
        location = prop == "jobLocation" or any(value == "jobLocation" for _, value in self.stack)
        content = attrs.get("content") or attrs.get("datetime")
        inside_job = prop == "__job__" or any(value == "__job__" for _, value in self.stack)
        if inside_job and prop and content is not None:
            if location and prop in ("streetAddress", "addressLocality", "addressRegion",
                                     "postalCode", "addressCountry"):
                self.locations.append(content)
                if prop == "addressCountry":
                    self.countries.append(content)
            elif prop in ("employmentType", "datePosted", "validThrough"):
                if prop in self.fields and self.fields[prop] != content:
                    raise SourceError("Conflicting SAP job metadata: " + prop)
                self.fields[prop] = content
        if tag not in ("area", "base", "br", "col", "embed", "hr", "img", "input",
                       "link", "meta", "param", "source", "track", "wbr"):
            self.stack.append((tag, prop))

    def handle_data(self, data):
        if self.anchor is not None:
            self.anchor_text.append(data)
        props = {prop for _, prop in self.stack}
        if "__job__" in props and "description" in props:
            self.description.append(data)
        if "__job__" in props and "title" in props:
            self.title.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self.anchor is not None:
            self.rows.append((self.anchor, " ".join(" ".join(self.anchor_text).split())))
            self.anchor = None
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index][0] == tag:
                del self.stack[index:]
                break


def sap_date(value):
    if not value:
        return None
    try:
        return datetime.strptime(value, "%a %b %d %H:%M:%S UTC %Y").replace(
            tzinfo=timezone.utc).isoformat()
    except ValueError:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).isoformat()
        except ValueError as exc:
            raise SourceError("Unrecognized SAP posting/deadline date") from exc


def detail(company, url, title, raw):
    page = SapPage(raw)
    match = re.search(r"/job/.+/(\d+)/?$", urlsplit(url).path)
    if (page.job_scopes != 1 or not match or
            " ".join(" ".join(page.title).split()) != title or not page.description):
        raise SourceError("SAP exact job title/description/posting identity unavailable")
    identifier = match[1]
    job = Job(company.name, identifier, title, canonical(url),
              "; ".join(dict.fromkeys(page.locations)), " ".join(page.description),
              employment=page.fields.get("employmentType"),
              posted=sap_date(page.fields.get("datePosted")),
              country=page.countries[0] if len(set(page.countries)) == 1 else None,
              source_kind="successfactors")
    deadline = sap_date(page.fields.get("validThrough"))
    if deadline and expired(deadline):
        job.rejection = "Application deadline passed"
    if identifier not in page.apply_ids or not still_open(raw):
        job.rejection = "Official SAP application is not accepting applications"
    return job


def verify(job, http, cached_page=None):
    final, raw = cached_page or http.get(job.url)
    http.allowed(final)
    if canonical(final) != job.url:
        return False
    current = detail(http.company, final, job.title, raw)
    return current.job_id == job.job_id and not current.rejection and admissible(current)


def inventory(company, http, url=None, first_page=None):
    url = url or company.career_url
    seed = urlsplit(url)
    initial_query = parse_qs(seed.query, keep_blank_values=True)
    category = re.fullmatch(r"(.*/go/[^/]+/\d+/)(?:\d+/)?", seed.path)
    jobs, seen, offset, total = [], {}, 0, None
    http.partial_jobs, http.discovery_errors = jobs, []
    http.progress_source, http.seen_count = url, 0
    http.application_cache = {}
    listings = []
    next_url = url
    while next_url:
        final, raw = first_page if first_page is not None else http.get(next_url)
        first_page = None
        http.allowed(final)
        if canonical(final) != canonical(next_url):
            raise SourceError("SAP inventory redirected outside its verified pagination URL")
        labels = re.findall(r'<span\b[^>]*class=["\'][^"\']*\bpaginationLabel\b[^>]*>'
                            r"(.*?)</span>", raw, re.S)
        ranges = {tuple(map(int, match.groups())) for label in labels
                  for match in [re.search(r"Results\s+([\d,]+)\s*[-\u2013]\s*([\d,]+)"
                                          r"\s+of\s+([\d,]+)", text(label).replace(",", ""))]
                  if match}
        if len(ranges) != 1:
            raise SourceError("SAP explicit result total/range unavailable")
        start, end, count = ranges.pop()
        if not 0 < count <= 10000 or start != offset + 1 or end < start or end > count:
            raise SourceError("SAP result range/total changed during pagination: expected start "
                              + str(offset + 1) + ", total " + str(total)
                              + "; received " + str((start, end, count)))
        if total is not None and count != total:
            http.discovery_failure_kind = "incomplete_enumeration"
            message = "SAP live inventory total changed during pagination"
            if message not in http.discovery_errors:
                http.discovery_errors.append(message)
        total = count
        http.enumerated = total
        parsed = SapPage(raw)
        page_rows = list(dict.fromkeys(parsed.rows))
        if len(page_rows) != end - start + 1:
            raise SourceError("SAP listing count does not match the displayed result range")
        for href, title in page_rows:
            absolute = canonical(urljoin(final, href))
            http.allowed(absolute)
            identifier = re.search(r"/job/.+/(\d+)/?$", urlsplit(absolute).path)
            if urlsplit(absolute).hostname != seed.hostname or not identifier:
                raise SourceError("SAP invalid/off-employer posting identity")
            identity = (absolute, title)
            if identifier[1] in seen:
                if seen[identifier[1]] != identity:
                    raise SourceError("SAP conflicting posting identity during pagination")
                http.discovery_failure_kind = "incomplete_enumeration"
                message = "SAP repeated identical posting during pagination"
                if message not in http.discovery_errors:
                    http.discovery_errors.append(message)
                continue
            seen[identifier[1]] = identity
            listings.append((absolute, title))
        http.seen_count = len(seen)
        offset = end
        if offset == total:
            break
        candidates = {}
        for href in Page(raw).links:
            target = urljoin(final, href)
            parts = urlsplit(target)
            query = parse_qs(parts.query, keep_blank_values=True)
            if parts.hostname != seed.hostname:
                continue
            if any(query.get(k, [""]) != values for k, values in initial_query.items()
                   if k != "startrow"):
                continue
            matches = (parts.path == category[1] + str(offset) + "/" if category else
                       parts.path == seed.path and query.get("startrow") == [str(offset)])
            if matches:
                candidates.setdefault(canonical(target), target)
        if len(candidates) != 1:
            raise SourceError("SAP unique next-page link with retained inventory filters unavailable")
        next_url = candidates.popitem()[1]
    http.enumerated = len(seen)
    if len(seen) != total:
        http.discovery_failure_kind = "incomplete_enumeration"
        http.discovery_errors.append("SAP unique listing count does not equal the last reported total")
    for application_url, title in listings:
        if not potential_role(title, company.name) or OTHER_LEVEL.search(title):
            continue
        try:
            final, raw = http.get(application_url)
            if canonical(final) != application_url:
                raise SourceError("SAP application redirected away from its exact posting")
            job = detail(company, application_url, title, raw)
            jobs.append(job)
            http.application_cache[job.job_id] = (final, raw)
            if not job.rejection:
                if admissible(job):
                    job.rejection = None
                elif job.rejection == "Full-time employment unavailable":
                    http.discovery_failure_kind = "source_metadata_unavailable"
                    http.discovery_errors.append(
                        "SAP public detail does not establish full-time employment: " + application_url)
        except SourceError as exc:
            http.discovery_failure_kind = exc.kind
            http.discovery_errors.append(str(exc) + ": " + application_url)
            if exc.kind in ("source_rate_limited", "portal_unavailable") and not str(exc).startswith("HTTP 404:"):
                break
    return jobs, url
