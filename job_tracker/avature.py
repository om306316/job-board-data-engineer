"""Observed Deloitte USI and Bloomberg server-rendered Avature inventories."""
import re
from datetime import datetime
from html.parser import HTMLParser
from urllib.parse import parse_qs, urljoin, urlsplit

from .eligibility import OTHER_LEVEL, potential_role, without_preferred
from .models import Job, canonical, text
from .sources import Page, SourceError, admissible, expired, job_postings, still_open


PORTALS = {
    "Deloitte USI": ("usijobs.deloitte.com", "/en_US/careersUSI"),
    "Bloomberg": ("bloomberg.avature.net", "/careers"),
}
VOID = frozenset(("area", "base", "br", "col", "embed", "hr", "img", "input",
                  "link", "meta", "param", "source", "track", "wbr"))


class AvaturePage(HTMLParser):
    def __init__(self, raw):
        super().__init__(convert_charrefs=True)
        self.stack, self.captures, self.values, self.rows = [], [], [], []
        self.row = None
        self.og_title = None
        self.detail_section = None
        self.feed(raw)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = set(attrs.get("class", "").split())
        ancestors = set().union(*(c for _, c in self.stack))
        if tag == "meta" and attrs.get("property") == "og:title":
            self.og_title = attrs.get("content")
        if tag == "article" and "article--result" in classes:
            if self.row is not None:
                raise SourceError("Nested Avature result record")
            self.row = {"href": None, "title": None, "locations": []}
        if tag == "article" and "article--details" in classes:
            self.detail_section = None
        if tag == "a" and self.row is not None and any(t == "h3" for t, _ in self.stack):
            if self.row["href"] is not None:
                raise SourceError("Ambiguous Avature result title link")
            self.row["href"] = attrs.get("href")
            self.captures.append((len(self.stack), "row-title", []))
        kinds = []
        if tag == "h3" and "article--details" in ancestors:
            kinds.append("section-title")
        if "list-item-location" in classes and self.row is not None:
            kinds.append("row-location")
        if "article__header__text__subtitle" in classes:
            kinds.append("subtitle")
        if tag == "p" and "article__header--locations" in ancestors:
            kinds.append("location")
        if "article__content__view__field__label" in classes:
            kinds.append("label")
        if "article__content__view__field__value" in classes:
            kinds.append("value")
        if ("field-value" in classes and "article--details" in ancestors
                and self.detail_section == "Position Summary"):
            kinds.append("body")
        for kind in kinds:
            self.captures.append((len(self.stack), kind, []))
        if tag not in VOID:
            self.stack.append((tag, classes))

    def handle_data(self, data):
        for _, _, parts in self.captures:
            parts.append(data)

    def handle_endtag(self, tag):
        index = next((i for i in range(len(self.stack) - 1, -1, -1)
                      if self.stack[i][0] == tag), None)
        if index is None:
            return
        remaining = []
        for depth, kind, parts in self.captures:
            if depth < index:
                remaining.append((depth, kind, parts))
                continue
            value = " ".join(" ".join(parts).split())
            if kind == "row-title" and self.row is not None:
                self.row["title"] = value
            elif kind == "row-location" and self.row is not None:
                self.row["locations"].append(value)
            elif kind == "section-title":
                self.detail_section = value
            else:
                self.values.append((kind, value))
        self.captures = remaining
        if tag == "article" and "article--result" in self.stack[index][1]:
            if not self.row or not self.row["href"] or not self.row["title"]:
                raise SourceError("Avature result identity/title unavailable")
            self.rows.append(self.row)
            self.row = None
        del self.stack[index:]


def _scope(company):
    expected = PORTALS.get(company.name)
    if expected is None:
        raise SourceError("Unverified Avature employer configuration")
    host, root = expected
    parts = urlsplit(company.career_url)
    if parts.hostname != host or parts.path.rstrip("/") != root + "/SearchJobs":
        raise SourceError("Avature employer/portal scope changed")
    return host, root


def _notice(http, message, kind="incomplete_enumeration"):
    http.discovery_failure_kind = kind
    if message not in http.discovery_errors:
        http.discovery_errors.append(message)


def _detail(job, http, cached_page=None):
    host, root = _scope(http.company)
    parts = urlsplit(job.url)
    if (job.company != http.company.name or job.source_kind != "avature"
            or parts.hostname != host or parts.query
            or not re.fullmatch(re.escape(root) + r"/JobDetail/[^/]+/" +
                                re.escape(job.job_id), parts.path)):
        raise SourceError("Avature detail identity is outside its employer/requisition scope")
    final, raw = cached_page if cached_page is not None else http.get(job.url)
    http.allowed(final)
    if canonical(final) != job.url:
        raise SourceError("Avature detail redirected away from its exact posting")
    page, parsed = Page(raw), AvaturePage(raw)
    applications = [urljoin(final, href) for href, label in page.anchor_links
                    if label.casefold() == "apply now"]
    if not applications or not still_open(raw):
        raise SourceError("Avature live application acceptance unavailable",
                          "application_verification_error")
    for application in applications:
        parts = urlsplit(canonical(application))
        if (parts.hostname != host or parts.path != root + "/Login"
                or parse_qs(parts.query, keep_blank_values=True) != {"jobId": [job.job_id]}):
            raise SourceError("Avature application is not bound to the exact employer/requisition")
    fields, label = {}, None
    for kind, value in parsed.values:
        if kind == "label":
            label = value
        elif kind == "value":
            fields.setdefault(label or "Title", []).append(value)
            label = None
    if http.company.name == "Deloitte USI":
        if job.title not in page.headings or not re.search(
                r"Requisition code:\s*" + re.escape(job.job_id) + r"\b", text(raw)):
            raise SourceError("Deloitte USI exact visible title/requisition unavailable")
        bodies = [value for kind, value in parsed.values if kind == "body"]
        locations = [value for kind, value in parsed.values if kind == "location"]
        if not locations:
            locations = [value for kind, value in parsed.values if kind == "subtitle"
                         and "Same job available" not in value]
        postings = [posting for script in page.scripts for posting in job_postings(script)]
        if (len(postings) != 1 or not isinstance(postings[0].get("identifier"), dict)
                or str(postings[0]["identifier"].get("value")) != job.job_id):
            raise SourceError("Deloitte USI structured requisition identity unavailable")
        posting = postings[0]
        if not bodies or text(posting.get("description", "")) != bodies[0]:
            raise SourceError("Deloitte USI primary visible/structured description mismatch")
        employment = posting.get("employmentType")
        if isinstance(employment, list):
            if any(not isinstance(value, str) for value in employment):
                raise SourceError("Invalid Deloitte USI employment metadata")
            employment = "; ".join(value for value in employment if value)
        if employment is not None and not isinstance(employment, str):
            raise SourceError("Invalid Deloitte USI employment metadata")
        posted = posting.get("datePosted")
        if posted is not None and not isinstance(posted, str):
            raise SourceError("Invalid Deloitte USI posting date")
        job.employment, job.posted = employment or None, posted or None
        if job.posted:
            try:
                datetime.strptime(job.posted, "%Y-%m-%d")
            except (TypeError, ValueError) as exc:
                raise SourceError("Invalid Deloitte USI posting date") from exc
        if posting.get("validThrough") and expired(posting["validThrough"]):
            raise SourceError("Deloitte USI application deadline passed", "application_verification_error")
        job.location = "; ".join(dict.fromkeys(value for value in locations if value))
        job.country = None
    else:
        if text(parsed.og_title or "") != job.title or fields.get("Title", [])[:1] != [job.title]:
            raise SourceError("Bloomberg exact visible job title unavailable")
        locations = fields.get("Location", [])
        if len(locations) != 1 or not re.search(
                r"(?<!\w)" + re.escape(locations[0]) + r"(?!\w)", job.location, re.I):
            raise SourceError("Bloomberg detail/listing location mismatch")
        bodies = [page.sections.get("Description & Requirements", "")]
        job.country = "India" if re.search(r"(?:^|,\s*)India\s*$", job.location, re.I) else None
        job.employment, job.posted = None, None
    if not bodies or not bodies[0] or not job.location:
        raise SourceError("Avature required job description/location unavailable")
    job.description = bodies[0]
    job.required_qualifications = without_preferred(job.description)
    return final, raw


def verify(job, http, cached_page=None):
    _detail(job, http, cached_page)
    return bool(admissible(job))


def inventory(company, http):
    host, root = _scope(company)
    url, jobs, seen, offset, total = company.career_url, [], {}, 0, None
    filters = parse_qs(urlsplit(url).query, keep_blank_values=True)
    http.partial_jobs, http.discovery_errors, http.application_cache = jobs, [], {}
    http.progress_source, http.seen_count = url, 0
    while url:
        final, raw = http.get(url)
        http.allowed(final)
        if canonical(final) != canonical(url):
            raise SourceError("Avature inventory pagination redirected")
        parsed, page = AvaturePage(raw), Page(raw)
        if company.name == "Deloitte USI":
            counts = {int(value) for value in re.findall(r'\bdata-total=["\'](\d+)["\']', raw)}
            if len(counts) != 1:
                raise SourceError("Deloitte USI explicit listing total unavailable")
            count = counts.pop()
        else:
            ranges = {tuple(map(int, row)) for row in re.findall(
                r"\b(\d+)\s*[-\u2013]\s*(\d+)\s+of\s+(\d+)\s+results\b", text(raw))}
            if len(ranges) != 1:
                raise SourceError("Bloomberg explicit listing range/total unavailable")
            start, end, count = ranges.pop()
            if start != offset + 1 or end != offset + len(parsed.rows):
                raise SourceError("Bloomberg listing range does not match records")
        if not 0 < count <= 10000 or not parsed.rows or len(parsed.rows) > 100:
            raise SourceError("Invalid Avature total/page size or safety limit exceeded")
        if total is not None and total != count:
            _notice(http, "Avature live inventory total changed during pagination")
        total = count
        for row in parsed.rows:
            target = canonical(urljoin(final, row["href"]))
            parts = urlsplit(target)
            match = re.fullmatch(re.escape(root) + r"/JobDetail/[^/]+/(\d+)", parts.path)
            if parts.hostname != host or not match or parts.query:
                raise SourceError("Avature off-employer or invalid native posting identity")
            identifier = match[1]
            identity = (target, row["title"])
            if identifier in seen:
                if seen[identifier] != identity:
                    raise SourceError("Conflicting Avature posting identity")
                _notice(http, "Avature repeated identical posting during pagination")
                continue
            seen[identifier] = identity
            http.seen_count = len(seen)
            if potential_role(row["title"]) and not OTHER_LEVEL.search(row["title"]):
                jobs.append(Job(company.name, identifier, row["title"], target,
                                "; ".join(row["locations"]), "", source_kind="avature"))
        offset += len(parsed.rows)
        if offset >= total:
            break
        candidates = {}
        for href in page.links:
            target = urljoin(final, href)
            parts = urlsplit(target)
            query = parse_qs(parts.query, keep_blank_values=True)
            if (parts.hostname == host and parts.path.rstrip("/") == root + "/SearchJobs"
                    and query.get("jobOffset") == [str(offset)]
                    and query.get("jobRecordsPerPage") == [str(len(parsed.rows))]
                    and all(query.get(key) == value for key, value in filters.items()
                            if key not in ("jobOffset", "jobRecordsPerPage"))):
                candidates.setdefault(canonical(target), target)
        if len(candidates) != 1:
            raise SourceError("Avature unique published next page with retained filters unavailable")
        url = candidates.popitem()[1]
    http.enumerated = len(seen)
    if len(seen) != total:
        _notice(http, "Avature unique count does not equal the last reported total")
    for job in jobs:
        try:
            http.application_cache[job.job_id] = _detail(job, http)
            if admissible(job):
                job.rejection = None
            elif job.rejection == "Full-time employment unavailable":
                _notice(http, job.rejection + ": " + job.url, "source_metadata_unavailable")
        except SourceError as exc:
            job.rejection = "Official Avature detail/application verification unavailable"
            _notice(http, str(exc) + ": " + job.url, exc.kind)
            if exc.kind in ("source_rate_limited", "portal_unavailable"):
                break
    return jobs, company.career_url
