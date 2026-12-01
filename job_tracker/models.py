from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from html import unescape
from html.parser import HTMLParser
import re
from typing import List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


def now() -> str:
    return datetime.now(timezone.utc).isoformat()


def data_engineering_title(title: str) -> bool:
    return bool(re.search(r"\bdata[\s-]*engineer(?:s|ing)?\b", title, re.I))


class TextParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.parts = []
        self.hidden = 0
        self.tags = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        hidden = (tag in ("script", "style", "template", "noscript") or "hidden" in attrs
                  or (attrs.get("aria-hidden") or "").lower() == "true"
                  or bool(re.search(r"display\s*:\s*none|visibility\s*:\s*hidden",
                                    attrs.get("style") or "", re.I)))
        if tag not in ("area", "base", "br", "col", "embed", "hr", "img", "input",
                       "link", "meta", "param", "source", "track", "wbr"):
            self.tags.append((tag, hidden))
            self.hidden += int(hidden)
        if not self.hidden and tag in ("p", "br", "li", "div", "h1", "h2", "h3"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        for index in range(len(self.tags) - 1, -1, -1):
            if self.tags[index][0] == tag:
                self.hidden -= sum(int(hidden) for _, hidden in self.tags[index:])
                del self.tags[index:]
                break

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def text(value: str) -> str:
    parser = TextParser()
    parser.feed(unescape(unescape(value or "")))
    return " ".join(" ".join(parser.parts).split())


def canonical(url: str) -> str:
    parts = urlsplit(url)
    if parts.scheme != "https" or not parts.hostname or parts.username or parts.password:
        raise ValueError("An official HTTPS URL is required")
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if not k.lower().startswith("utm_") and k.lower() not in
             ("source", "ref", "referrer", "lever-source")
             and not (parts.hostname.lower().endswith("amazon.jobs") and k.lower() in ("cmpid", "ss"))]
    return urlunsplit(("https", parts.netloc.lower(), parts.path or "/",
                       urlencode(sorted(query)), ""))


@dataclass
class Job:
    company: str
    job_id: str
    title: str
    url: str
    location: str
    description: str
    employment: Optional[str] = None
    posted: Optional[str] = None
    updated: Optional[str] = None
    arrangement: Optional[str] = None
    experience: Optional[str] = None
    level: Optional[str] = None
    country: Optional[str] = None
    verified: bool = False
    evidence: List[str] = field(default_factory=list)
    rejection: Optional[str] = None
    source_kind: Optional[str] = None
    verification_url: Optional[str] = None
    required_qualifications: Optional[str] = None
    tier: str = "excluded"
    minimum_experience: Optional[int] = None
    fit_score: int = 0
    matched_skills: List[str] = field(default_factory=list)
    fit: str = "aligned"
    fit_reasons: List[str] = field(default_factory=list)

    def data(self):
        return asdict(self)


@dataclass(frozen=True)
class Company:
    name: str
    career_url: str
    kind: str = "portal"
    board: Optional[str] = None
    trusted_hosts: Tuple[str, ...] = ()
    additional_urls: Tuple[str, ...] = ()
    employer_names: Tuple[str, ...] = ()


@dataclass
class Coverage:
    company: str
    status: str
    source: str
    seen: int = 0
    eligible: int = 0
    errors: List[str] = field(default_factory=list)
    jobs: List[Job] = field(default_factory=list)
    failure_kind: Optional[str] = None
    needs_review: int = 0
    scope: str = "full_inventory"
