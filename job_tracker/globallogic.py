"""Employer-published GlobalLogic India pages and requisition-bound application forms."""
import re
from datetime import datetime
from urllib.parse import parse_qs, urljoin, urlsplit

from .eligibility import OTHER_LEVEL, potential_role, without_preferred
from .models import Job, canonical
from .sources import Page, SourceError, admissible, still_open


ROOT = "https://www.globallogic.com/in/career-search-page/"
HOST = "www.globallogic.com"
PAGE_SIZE = 10
MAX_PAGES = 500
UNVERIFIED = "Official GlobalLogic detail/application verification unavailable"


class GlobalLogicPage(Page):
    def __init__(self, raw):
        self.cards, self.card, self.card_field = [], None, None
        self.pager, self.next_urls, self.current_pages = [], [], []
        self.current_parts = None
        self.depth, self.block = 0, None
        self.metadata, self.banner = {}, {}
        self.application, self.application_seen, self.apply_enabled = None, False, False
        super().__init__(raw)

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = attrs.get("class", "").split()
        if tag == "a" and "job_box" in classes:
            if self.card is not None:
                raise SourceError("Nested GlobalLogic native posting card")
            self.card = {"url": attrs.get("href"), "locations": [], "title": ""}
        if self.card is not None:
            if tag == "h4":
                self.card_field = ("title", [])
            elif tag == "span" and "job_location" in classes:
                self.card_field = ("locations", [])
        if tag == "a" and "page-numbers" in classes:
            self.pager.append(attrs.get("href", ""))
            if "next" in classes:
                self.next_urls.append(attrs.get("href", ""))
        if tag == "span" and "page-numbers" in classes and "current" in classes:
            if attrs.get("aria-current") != "page":
                raise SourceError("GlobalLogic current-page marker unavailable")
            self.current_parts = []
        if tag == "div":
            self.depth += 1
            kind = next((name for name in ("career_banner_details", "career_banner_code",
                                          "career_banner_sub_head") if name in classes), None)
            if kind:
                if self.block:
                    raise SourceError("Nested GlobalLogic native metadata")
                self.block = (self.depth, kind, [])
        if (self.block and self.block[1] == "career_banner_details" and self.block[2][:1] == ["Location"]
                and (tag in ("p", "li", "br") or "job_location" in classes)):
            self.block[2].append("\n")
        if tag == "form" and attrs.get("id") == "applynow-form":
            if self.application_seen or attrs.get("method", "").casefold() != "post":
                raise SourceError("Ambiguous GlobalLogic native application form")
            self.application_seen, self.application = True, {}
        if tag == "input" and self.application is not None:
            name, value = attrs.get("name"), attrs.get("value", "")
            if name in ("mailIRC", "mailTitle"):
                if name in self.application:
                    raise SourceError("Ambiguous GlobalLogic application identity")
                self.application[name] = value
            if (attrs.get("id") == "applynow-arrow" and attrs.get("type") == "submit"
                    and value == "Submit" and "disabled" not in attrs
                    and (attrs.get("aria-disabled") or "").casefold() != "true"):
                self.apply_enabled = True
        super().handle_starttag("h2" if tag == "h4" else tag, list(attrs.items()))

    def handle_data(self, value):
        if self.card_field is not None:
            self.card_field[1].append(value)
        if self.current_parts is not None:
            self.current_parts.append(value)
        if self.block is not None:
            if self.block[1] == "career_banner_details" and self.block[2][:1] == ["Location"]:
                self.block[2].append(re.sub(r"\s+", " ", value))
            elif value.strip():
                self.block[2].append(" ".join(value.split()))
        super().handle_data(value)

    def handle_endtag(self, tag):
        if self.card_field is not None and tag in ("span", "h4"):
            field, parts = self.card_field
            value = " ".join(" ".join(parts).split())
            if field == "locations":
                self.card[field].append(value)
            else:
                self.card[field] = value
            self.card_field = None
        if tag == "a" and self.card is not None:
            self.cards.append(self.card)
            self.card = None
        if tag == "span" and self.current_parts is not None:
            value = "".join(self.current_parts).strip()
            if not value.isdigit():
                raise SourceError("GlobalLogic native current page malformed")
            self.current_pages.append(int(value))
            self.current_parts = None
        if tag == "div":
            if self.block is not None and self.block[0] == self.depth:
                _, kind, parts = self.block
                if kind == "career_banner_details":
                    if len(parts) < 2 or parts[0] in self.metadata:
                        raise SourceError("GlobalLogic native field unavailable or duplicated")
                    if parts[0] == "Location":
                        self.metadata["Location"] = "; ".join(" ".join(line.split()) for line in
                                                              "".join(parts[1:]).splitlines() if line.strip())
                    else:
                        self.metadata[parts[0]] = " ".join(parts[1:])
                else:
                    if kind in self.banner:
                        raise SourceError("GlobalLogic native banner duplicated")
                    self.banner[kind] = " ".join(parts)
                self.block = None
            self.depth -= 1
        if tag == "form" and self.application is not None:
            self.application_fields = self.application
            self.application = None
        super().handle_endtag("h2" if tag == "h4" else tag)


def _page_number(url):
    parts = urlsplit(canonical(url))
    match = re.fullmatch(r"/in/career-search-page/(?:page/([1-9]\d*)/)?", parts.path)
    if (parts.hostname != HOST or not match
            or parse_qs(parts.query, keep_blank_values=True) != {"location": ["india"]}):
        raise SourceError("GlobalLogic India search scope changed")
    return int(match[1]) if match[1] else 1


def _scope(company):
    if company.name != "GlobalLogic" or _page_number(company.career_url) != 1:
        raise SourceError("Unverified GlobalLogic employer/India configuration")


def _posting(url):
    parts = urlsplit(canonical(url))
    match = re.fullmatch(r"/in/careers/[^/]+-(irc[1-9]\d*)/", parts.path)
    if parts.hostname != HOST or not match or parts.query:
        raise SourceError("GlobalLogic native posting URL unavailable")
    return match[1].upper()


def _notice(http, message, kind="incomplete_enumeration"):
    http.discovery_failure_kind = kind
    if message not in http.discovery_errors:
        http.discovery_errors.append(message)


def _detail(job, http, cached_page=None):
    _scope(http.company)
    if (job.company != http.company.name or job.source_kind != "globallogic"
            or _posting(job.url) != job.job_id):
        raise SourceError("GlobalLogic native employer/requisition mismatch")
    final, raw = cached_page if cached_page is not None else http.get(job.url)
    http.allowed(final)
    if canonical(final) != job.url:
        raise SourceError("GlobalLogic detail redirected away from its exact requisition")
    page = GlobalLogicPage(raw)
    fields = getattr(page, "application_fields", {})
    if (page.banner.get("career_banner_code") != job.job_id or job.title not in page.headings
            or fields.get("mailIRC") != job.job_id
            or canonical(fields.get("mailTitle", "")) != job.url
            or not page.apply_enabled or not still_open(raw)):
        raise SourceError("GlobalLogic exact title/requisition/enabled application unavailable",
                          "application_verification_error")
    sections = [page.sections.get(name, "") for name in (
        "Description", "Requirements", "Job responsibilities")]
    location = page.metadata.get("Location")
    if not sections[0] or not location:
        raise SourceError("GlobalLogic native description/location unavailable",
                          "source_metadata_unavailable")
    job.location, job.country = location, None
    job.description = " ".join(section for section in sections if section)
    job.required_qualifications = " ".join(without_preferred(section) for section in sections)
    experience = page.metadata.get("Experience")
    if experience:
        job.required_qualifications += " Required experience: " + experience + "."
    job.employment = page.metadata.get("Employment Type") or page.metadata.get("Job Type")
    job.arrangement = page.metadata.get("Work Model")
    published = page.banner.get("career_banner_sub_head")
    job.posted, job.updated = None, None
    if published:
        try:
            job.posted = datetime.strptime(published, "Published on %d %B %Y").date().isoformat()
        except ValueError as exc:
            raise SourceError("GlobalLogic native publication date malformed") from exc
    return final, raw


def verify(job, http, cached_page=None):
    _detail(job, http, cached_page)
    return bool(admissible(job))


def inventory(company, http):
    _scope(company)
    jobs, seen, bound, page_number, url = [], {}, None, 1, company.career_url
    http.partial_jobs, http.discovery_errors, http.application_cache = jobs, [], {}
    http.progress_source, http.seen_count = company.career_url, 0
    while True:
        final, raw = http.get(url)
        http.allowed(final)
        if canonical(final) != canonical(url) or _page_number(final) != page_number:
            raise SourceError("GlobalLogic requested India page was not preserved")
        page = GlobalLogicPage(raw)
        numbers = [_page_number(urljoin(final, value)) for value in page.pager]
        if page.current_pages != [page_number] or len(page.next_urls) > 1:
            raise SourceError("GlobalLogic explicit current/next page unavailable")
        last = max(numbers + [page_number])
        if (last > MAX_PAGES or not page.cards or len(page.cards) > PAGE_SIZE
                or page_number < last and len(page.cards) != PAGE_SIZE):
            raise SourceError("GlobalLogic published page range/card count unavailable or truncated")
        if bound is not None and last != bound:
            _notice(http, "GlobalLogic live last-page range changed during pagination")
        bound = last
        for card in page.cards:
            target = canonical(urljoin(final, card["url"] or ""))
            identifier = _posting(target)
            if re.findall(r"\bIRC[1-9]\d*\b", card["title"]) != [identifier]:
                raise SourceError("GlobalLogic card title/native requisition mismatch")
            identity = (card["title"], target)
            if identifier in seen:
                if seen[identifier] != identity:
                    raise SourceError("Conflicting GlobalLogic native posting identity")
                _notice(http, "GlobalLogic repeated identical posting during pagination")
                continue
            seen[identifier] = identity
            http.seen_count = len(seen)
            if potential_role(card["title"]) and not OTHER_LEVEL.search(card["title"]):
                jobs.append(Job(company.name, identifier, card["title"], target,
                                "; ".join(card["locations"]), "", source_kind="globallogic",
                                rejection=UNVERIFIED))
        if page_number == last:
            if page.next_urls:
                raise SourceError("GlobalLogic last page still publishes a next page")
            break
        if not page.next_urls or _page_number(urljoin(final, page.next_urls[0])) != page_number + 1:
            raise SourceError("GlobalLogic published next page unavailable or noncontiguous")
        url, page_number = urljoin(final, page.next_urls[0]), page_number + 1
    http.enumerated = len(seen)
    for job in jobs:
        try:
            http.application_cache[job.job_id] = _detail(job, http)
            if admissible(job):
                job.rejection = None
            elif job.rejection == "Full-time employment unavailable":
                _notice(http, job.rejection + ": " + job.url, "source_metadata_unavailable")
            elif job.rejection in (
                    "Explicit country is outside India", "Location names an outside-India country",
                    "India location unverified; remote alone is insufficient"):
                _notice(http, "GlobalLogic India search included non-India/unverified detail: "
                        + job.url, "source_record_unavailable")
        except SourceError as exc:
            job.rejection = UNVERIFIED
            _notice(http, str(exc) + ": " + job.url, exc.kind)
            if exc.kind in ("source_rate_limited", "portal_unavailable"):
                break
    return jobs, company.career_url
