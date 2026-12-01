"""Readers for employer-published inventories outside the shared ATS adapters."""
import json
import re
from urllib.parse import parse_qs, quote, urlencode, urljoin, urlsplit

from .eligibility import INDIA, OTHER_LEVEL, potential_role, without_preferred
from .models import Job, canonical, text
from .sources import (
    Page, SourceError, admissible, expired, job_postings, still_open, structured_job,
)


GOLDMAN_API = "https://api-higher.gs.com/gateway/api/v1/graphql"
GOLDMAN_FILTERS = """query GetRoleFilters(
  $filterCategories: [RoleSearchFilterCategoryType!],
  $experiences: [RoleSearchExperience!]!
) { roleSearchFilters(categories: $filterCategories, experiences: $experiences) {
  filterCategoryType { code description }
  filters { filter count subFilters { filter count } }
} }"""
GOLDMAN_SEARCH = """query GetRoles($searchQueryInput: RoleSearchQueryInput!) {
  roleSearch(searchQueryInput: $searchQueryInput) {
    totalCount items { roleId corporateTitle jobTitle
      locations { primary state country city } status
      jobType { code description } externalSource { sourceId }
    }
  }
}"""
GOLDMAN_DETAIL = """query GetRoleById(
  $externalSourceId: String!, $externalSourceFetch: Boolean
) { role(externalSourceId: $externalSourceId, externalSourceFetch: $externalSourceFetch) {
  roleId corporateTitle jobTitle locations { primary state country city }
  descriptionHtml jobType { code description } applyActive status
  externalSource { externalApplicationUrl applyInExternalSource sourceId }
} }"""


def progress(http, jobs, source):
    http.partial_jobs, http.progress_source, http.seen_count = jobs, source, 0
    http.discovery_errors = []


def incomplete(http, message, kind="source_metadata_unavailable"):
    http.discovery_failure_kind = kind
    http.discovery_errors.append(message)


def checked_total(value):
    if type(value) is not int or not 0 <= value <= 10000:
        raise SourceError("Missing or invalid inventory total")
    return value


def ibm_keyword(company, http):
    final, _ = http.get(company.career_url)
    landing = urlsplit(final)
    confluent = company.name == "Confluent" and company.kind == "ibm_keyword"
    ibm = company.name == "IBM" and company.kind == "ibm"
    if (not (confluent or ibm) or landing.hostname != "www.ibm.com"
            or landing.path != "/careers/search" or
            (parse_qs(landing.query).get("q") != ["confluent"] if confluent else bool(landing.query))):
        raise SourceError("Official " + ("Confluent-to-IBM keyword search" if confluent else
                                        "IBM inventory landing") + " redirect changed")
    query = "confluent" if confluent else "*"
    source = "https://www-api.ibm.com/search/api/v2"
    jobs, seen, offset, total = [], set(), 0, None
    progress(http, jobs, source)
    if confluent:
        incomplete(http, "India-filtered IBM keyword query is not an exclusive Confluent inventory; "
                   "only explicitly Confluent-branded roles are considered", "targeted_keyword_query")
    http.application_cache = {}
    while total is None or offset < total:
        payload = {
            "appId": "careers", "scopes": ["careers2"],
            "query": {"bool": {"must": [{"simple_query_string": {
                "query": query, "fields": ["keywords^1", "body^1", "url^2", "description^2",
                                              "h1s_content^2", "title^3", "field_text_01"]}}]}},
            "post_filter": {"term": {"field_keyword_05": "India"}},
            "size": 30, "from": offset, "sort": [{"_id": "asc"}],
            "lang": "zz", "localeSelector": {}, "sm": {"query": query, "lang": "zz"},
            "_source": ["_id", "title", "url", "description", "language", "entitled",
                        "field_keyword_17", "field_keyword_08", "field_keyword_18", "field_keyword_19"],
        }
        data = http.json(source, payload)
        shards, hits = data["_shards"], data["hits"]
        count = checked_total(hits["total"]["value"])
        if (data.get("timed_out") is not False or hits["total"].get("relation") != "eq"
                or type(shards.get("total")) is not int or shards["total"] < 1
                or shards.get("successful") != shards["total"] or shards.get("failed") != 0
                or (total is not None and count != total)):
            raise SourceError("IBM query timed out, shard/total incomplete, or inventory total changed")
        total, rows = count, hits["hits"]
        http.enumerated = total
        if not isinstance(rows, list) or len(rows) != min(30, total - offset):
            raise SourceError("IBM query pagination ended early or returned an unexpected page size")
        for row in rows:
            value = row["_source"]
            parts = urlsplit(value["url"])
            identifiers = parse_qs(parts.query).get("jobId", [])
            if (parts.scheme != "https" or parts.hostname != "careers.ibm.com"
                    or not re.fullmatch(r"(?:/en_US)?/careers/JobDetail", parts.path)
                    or len(identifiers) != 1 or not identifiers[0].isdigit()
                    or identifiers[0] in seen):
                raise SourceError("IBM invalid/repeated requisition ID or nonofficial detail URL")
            identifier = identifiers[0]
            seen.add(identifier)
            http.seen_count = len(seen)
            title, summary = text(value["title"]), text(value.get("description", ""))
            branded = bool(re.search(r"\bConfluent\b", title, re.I)
                           or re.match(r"At Confluent\b", summary, re.I))
            if branded != confluent:
                continue
            if not potential_role(title) or OTHER_LEVEL.search(title):
                continue
            url = "https://careers.ibm.com/en_US/careers/JobDetail?" + urlencode({"jobId": identifier})
            job = Job(company.name, identifier, title, url, text(value.get("field_keyword_19", "")),
                      summary, source_kind=company.kind)
            jobs.append(job)
            detail_final, raw = http.get(url)
            page = Page(raw)
            postings = [p for script in page.scripts for p in job_postings(script)
                        if text(p.get("title", "")) == title]
            if canonical(detail_final) != url or len(postings) != 1:
                job.rejection = "Exact official job detail metadata unavailable"
                incomplete(http, job.rejection + ": " + url, "application_verification_error")
                continue
            detail = structured_job(company, postings[0], detail_final, job)
            if detail.job_id != identifier or detail.url != url:
                raise SourceError("IBM listed/detail identity mismatch")
            detail.source_kind = company.kind
            # IBM's JSON-LD omits the separate mandatory qualifications section.
            detail.required_qualifications = without_preferred(text(raw))
            detail.arrangement = value.get("field_keyword_17") or detail.arrangement
            jobs[-1] = detail
            http.application_cache[identifier] = (detail_final, raw)
            if not detail.employment:
                detail.rejection = "Full-time employment unavailable"
                incomplete(http, "IBM detail does not establish full-time employment: " + url)
        offset += len(rows)
    if len(seen) != total:
        raise SourceError("IBM unique requisition count mismatch")
    return jobs, source


def objects(values):
    pending = list(values)
    while pending:
        value = pending.pop()
        if isinstance(value, dict):
            yield value
            pending.extend(value.values())
        elif isinstance(value, list):
            pending.extend(value)


def next_props(raw):
    match = re.search(r'<script\b[^>]*\bid=["\']__NEXT_DATA__["\'][^>]*>(.*?)</script>',
                      raw, re.S)
    if not match:
        raise SourceError("Published Next.js page data unavailable")
    return json.loads(match[1])["props"]["pageProps"]


def flight_records(raw):
    chunks = []
    for match in re.finditer(r'<script>self\.__next_f\.push\((.*?)\)</script>', raw, re.S):
        part = json.loads(match[1])
        if len(part) == 2 and part[0] == 1 and isinstance(part[1], str):
            chunks.append(part[1])
    stream, records, position = "".join(chunks).encode("utf-8"), {}, 0
    while position < len(stream):
        if stream[position:position + 1] in (b"\r", b"\n"):
            position += 1
            continue
        colon = stream.find(b":", position)
        if colon < 0:
            raise SourceError("Truncated public Flight record")
        identifier = stream[position:colon].decode("ascii")
        if identifier and not re.fullmatch("[0-9a-f]+", identifier):
            raise SourceError("Unexpected public Flight record ID")
        start = colon + 1
        if stream[start:start + 1] == b"T":
            comma = stream.index(b",", start)
            end = comma + 1 + int(stream[start + 1:comma], 16)
            if end > len(stream):
                raise SourceError("Truncated public Flight text")
            value = stream[comma + 1:end].decode("utf-8")
        else:
            end = stream.find(b"\n", start)
            if end < 0:
                end = len(stream)
            encoded = stream[start:end].decode("utf-8")
            value = json.loads(encoded) if encoded[:1] in ('[', '{', '"') else None
        if identifier and value is not None:
            if identifier in records:
                raise SourceError("Repeated public Flight data record")
            records[identifier] = value
        position = end
    if not records:
        raise SourceError("Public Flight page data unavailable")
    return records


def kula(company, http):
    source = "https://careers.kula.ai/" + quote(company.board, safe="") + "?jobs=true"
    final, raw = http.get(source)
    records = flight_records(raw)
    values = list(objects(records.values()))
    names = {name.casefold() for name in (company.name,) + company.employer_names}
    branded = [v for v in values if str(v.get("company_name", "")).casefold() in names]
    containers = [v for v in values if v.get("accountName") == company.board
                  and isinstance(v.get("jobs"), list) and "departments" in v and "locations" in v]
    if not branded or len(containers) != 1:
        raise SourceError("Kula employer/account/full-list contract mismatch")
    rows = containers[0]["jobs"]
    links = {}
    for link in Page(raw).links:
        match = re.fullmatch("/" + re.escape(company.board) + r"/(\d+)-[^/]+", urlsplit(link).path)
        if match:
            links[match[1]] = canonical(urljoin(final, link))
    identifiers = [str(row["id"]) for row in rows]
    if len(set(identifiers)) != len(rows) or set(identifiers) != set(links):
        raise SourceError("Kula full published array/rendered application-link count mismatch")
    if len({row["account_id"] for row in rows}) > 1:
        raise SourceError("Kula mixed employer accounts")
    jobs = []
    progress(http, jobs, source)
    http.enumerated = http.seen_count = len(rows)
    for row in rows:
        identifier = str(row["id"])
        detail = row["ats_job"]
        description = detail.get("job_description") or ""
        if re.fullmatch(r"\$[0-9a-f]+", description):
            description = records.get(description[1:])
            if not isinstance(description, str):
                raise SourceError("Kula job description reference unavailable")
        offices = detail.get("offices", [])
        locations = [o.get("location") or o.get("city") or o.get("name") for o in offices]
        countries = {o.get("country_code") or o.get("country") for o in offices} - {None, ""}
        job = Job(company.name, identifier, row["title"], links[identifier],
                  "; ".join(v for v in locations if v), text(description),
                  employment=detail.get("employment_type"), posted=row.get("launch_at"),
                  country=next(iter(countries)) if len(countries) == 1 else None,
                  arrangement={"office": "On-site", "remote": "Remote", "hybrid": "Hybrid"}.get(
                      detail.get("workplace")), source_kind="kula")
        if (row.get("listed") is not True or row.get("on_career_page") is not True
                or row.get("is_confidential") is not False
                or row.get("kind") not in ("external", "internal_and_external")):
            job.rejection = "Not an explicitly public external opening"
        elif row.get("end_at") and expired(row["end_at"]):
            job.rejection = "Application deadline passed"
        elif row.get("launch_at") and not expired(row["launch_at"]):
            job.rejection = "Opening is not yet published"
        jobs.append(job)
    return jobs, source


def jibe(company, http):
    base = "https://" + urlsplit(company.career_url).netloc + "/api/jobs"
    jobs, seen, page, total = [], set(), 1, None
    progress(http, jobs, base)
    while total is None or len(seen) < total:
        data = http.json(base + "?" + urlencode({"limit": 100, "page": page, "country": "India"}))
        count = checked_total(data.get("totalCount"))
        if total is not None and total != count:
            raise SourceError("Jibe India inventory total changed")
        total, http.enumerated = count, count
        rows = data.get("jobs")
        if not isinstance(rows, list) or (not rows and len(seen) < total):
            raise SourceError("Jibe India pagination ended early")
        for item in rows:
            row = item["data"]
            identifier = row["req_id"]
            if (not isinstance(identifier, str) or not identifier.isdigit()
                    or row.get("slug") != identifier or identifier in seen
                    or row.get("country") != "India" or row.get("country_code") != "IN"
                    or row.get("brand") != "Susquehanna International Group, LLP"):
                raise SourceError("Jibe India/employer/requisition identity mismatch")
            seen.add(identifier)
            http.seen_count = len(seen)
            job = Job(company.name, identifier, row["title"],
                      canonical(urljoin(company.career_url + "/", identifier)),
                      row.get("full_location") or row.get("city", ""),
                      text(row.get("description", "")), employment=row.get("employment_type"),
                      posted=row.get("posted_date"), updated=row.get("update_date"),
                      country=row["country_code"], source_kind="jibe")
            if row.get("searchable") is not True or row.get("applyable") is not True or row.get("internal") is not False:
                job.rejection = "Not an explicitly searchable, accepting external opening"
            jobs.append(job)
        page += 1
    if len(seen) != total:
        raise SourceError("Jibe unique India listing count mismatch")
    return jobs, base


def goldman_query(http, operation, query, variables):
    data = http.json(GOLDMAN_API, {"operationName": operation, "query": query, "variables": variables})
    if data.get("errors") or not isinstance(data.get("data"), dict):
        raise SourceError("Goldman public GraphQL returned errors or missing data")
    return data["data"]


def goldman_role(http, identifier):
    return goldman_query(http, "GetRoleById", GOLDMAN_DETAIL, {
        "externalSourceId": identifier, "externalSourceFetch": True})["role"]


def update_goldman(job, detail):
    if detail.get("externalSource", {}).get("sourceId") != job.job_id or detail.get("jobTitle") != job.title:
        raise SourceError("Goldman listed/detail requisition identity mismatch")
    locations = detail["locations"]
    job.location = "; ".join(", ".join(p[k] for k in ("city", "state", "country") if p.get(k))
                             for p in locations)
    countries = {p.get("country") for p in locations}
    job.country = "India" if countries == {"India"} else None
    job.description = text(detail.get("descriptionHtml", ""))
    job.employment = (detail.get("jobType") or {}).get("description")
    job.level = detail.get("corporateTitle")


def goldman(company, http):
    categories = goldman_query(http, "GetRoleFilters", GOLDMAN_FILTERS, {
        "filterCategories": ["LOCATION"], "experiences": ["EARLY_CAREER", "PROFESSIONAL"]
    })["roleSearchFilters"]
    india = [f for c in categories if c["filterCategoryType"]["code"] == "LOCATION"
             for f in c["filters"] if f["filter"] == "India"]
    if len(india) != 1:
        raise SourceError("Goldman explicit India location facet unavailable")
    expected = checked_total(india[0]["count"])
    jobs, seen, page, total, missing_employment = [], set(), 0, None, 0
    progress(http, jobs, GOLDMAN_API)
    while total is None or len(seen) < total:
        data = goldman_query(http, "GetRoles", GOLDMAN_SEARCH, {"searchQueryInput": {
            "page": {"pageSize": 20, "pageNumber": page},
            "filters": [{"filterCategoryType": "LOCATION", "filters": [{"filter": "India", "subFilters": []}]}],
            "experiences": ["EARLY_CAREER", "PROFESSIONAL"], "searchTerm": ""
        }})["roleSearch"]
        count = checked_total(data.get("totalCount"))
        if count != expected or (total is not None and count != total):
            raise SourceError("Goldman India facet/search total changed")
        total, http.enumerated = count, count
        rows = data.get("items")
        if not isinstance(rows, list) or (not rows and len(seen) < total):
            raise SourceError("Goldman pagination ended early")
        for row in rows:
            identifier, role_id = row["externalSource"]["sourceId"], row["roleId"]
            if (not isinstance(identifier, str) or not identifier.isdigit() or identifier in seen
                    or not isinstance(role_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", role_id)
                    or not any(p.get("country") == "India" for p in row["locations"])):
                raise SourceError("Goldman India/requisition identity mismatch")
            seen.add(identifier)
            http.seen_count = len(seen)
            job = Job(company.name, identifier, row["jobTitle"],
                      "https://higher.gs.com/roles/" + role_id, "", "", source_kind="goldman",
                      verification_url=GOLDMAN_API)
            update_goldman(job, row)
            if potential_role(job.title, company.name) and not OTHER_LEVEL.search(job.title):
                detail = goldman_role(http, identifier)
                if detail.get("roleId") != role_id:
                    raise SourceError("Goldman role identity changed")
                update_goldman(job, detail)
                if detail.get("applyActive") is not True or detail.get("status") != "POSTED":
                    job.rejection = "Official application action is not active"
                elif admissible(job):
                    job.rejection = None
                elif job.rejection == "Full-time employment unavailable":
                    missing_employment += 1
            jobs.append(job)
        page += 1
    if len(seen) != total:
        raise SourceError("Goldman unique India listing count mismatch")
    if missing_employment:
        incomplete(http, "Goldman India inventory fully enumerated, but {} otherwise-in-scope roles "
                    "have jobType=null and no explicit full-time statement; corporate ranks were not "
                    "mapped from years alone".format(missing_employment))
    return jobs, GOLDMAN_API


def deshaw_job(company, value, url):
    metadata = value["jobMetadata"]
    description = value["jobDescription"]
    content = " ".join(text(description.get(k) or "") for k in (
        "websiteDescription", "responsibilitiesHtml", "peopleWeAreLookingForHtml", "peopleWeAreLookingForStr"))
    job = Job(company.name, str(value["id"]), value["displayName"], canonical(url),
              "; ".join(p["name"] for p in metadata["jobLocations"]), content,
              employment="Full-time (Regular FT)" if metadata.get("workStatus") == "Regular FT"
              else metadata.get("workStatus"), source_kind="deshaw")
    if value.get("activeOnJobsListing") is not True or metadata.get("isExploratory") is not False:
        job.rejection = "Not a specific, publicly active opening"
    elif value.get("validToDate") and expired(value["validToDate"]):
        job.rejection = "Application deadline passed"
    # The detail page's datePosted is regenerated on render, not a confirmed posting date.
    return job


def deshaw(company, http):
    final, raw = http.get(company.career_url)
    props = next_props(raw)
    rows = props.get("regularJobs")
    if (props.get("jobsFetchingError") is not False or props.get("notMainUrl") is not False
            or not isinstance(rows, list) or not isinstance(props.get("regularFilters"), dict)):
        raise SourceError("D. E. Shaw public full-list/error contract unavailable")
    jobs, seen = [], set()
    progress(http, jobs, final)
    http.enumerated = len(rows)
    for row in rows:
        value = row["data"]
        identifier = value["id"]
        if (type(identifier) is not int or identifier <= 0 or identifier in seen
                or row.get("id") != identifier or row.get("displayName") != value.get("displayName")):
            raise SourceError("D. E. Shaw public requisition identity mismatch")
        seen.add(identifier)
        http.seen_count = len(seen)
        slug = value["jobUrl"].lower()
        if not re.fullmatch(r"[a-z0-9-]+-" + str(identifier), slug):
            raise SourceError("D. E. Shaw published detail URL/ID mismatch")
        jobs.append(deshaw_job(company, value, urljoin(final, slug)))
    links = {int(m[1]) for link in Page(raw).links
             for m in [re.search(r"/careers/[^/?]+-(\d+)$", urlsplit(link).path)] if m}
    if not seen.issuperset(links):
        raise SourceError("D. E. Shaw rendered listings missing from public array")
    return jobs, final


def quadeye(company, http):
    source = "https://www.quadeye.com/api/zoho-recruit/job-openings"
    data = http.json(source)
    rows = data.get("data")
    if data.get("success") is not True or not isinstance(rows, list):
        raise SourceError("Quadeye public job proxy returned an error or changed schema")
    jobs, seen = [], set()
    progress(http, jobs, source)
    for row in rows:
        identifier = row["id"]
        if not isinstance(identifier, str) or not identifier.isdigit() or identifier in seen:
            raise SourceError("Quadeye invalid/repeated requisition ID")
        seen.add(identifier)
        http.seen_count = len(seen)
        title = row["Posting_Title"]
        slug = re.sub(r"-+", "-", re.sub(r"\s+", "-", re.sub(r"[^a-z0-9\s-]", "", title.lower().strip())))
        locations = row.get("Job_Location") or [row.get("City", "")]
        if not isinstance(locations, list):
            raise SourceError("Quadeye location schema changed")
        job = Job(company.name, identifier, title,
                  canonical("https://www.quadeye.com/jobs/" + identifier + "/" + slug + "?source=CareerSite"),
                  "; ".join(locations), text(row.get("Job_Description", "")),
                  employment=row.get("Job_Type"), source_kind="quadeye")
        if row.get("Publish") is not True or row.get("Job_Opening_Status") != "In-progress" or row.get("Date_Closed"):
            job.rejection = "Not an explicitly published, open requisition"
        jobs.append(job)
    incomplete(http, "Quadeye's employer-published cached proxy exposes {} records but omits Zoho's "
                "total/page/more-records sentinels; exhaustive enumeration cannot be verified"
                .format(len(rows)), "incomplete_enumeration")
    return jobs, source


def optiver(company, http):
    source = "https://www.optiver.com/en/api/v1/jobs"
    jobs, seen, offset, total = [], set(), 0, None
    progress(http, jobs, source)
    while total is None or offset < total:
        data = http.json(source + "?" + urlencode({"from": offset, "size": 16}))
        count = checked_total(data.get("totalCount"))
        if total is not None and total != count:
            raise SourceError("Optiver published inventory total changed")
        total, http.enumerated = count, count
        rows = data.get("items")
        if not isinstance(rows, list) or (not rows and offset < total):
            raise SourceError("Optiver pagination ended before total")
        for row in rows:
            url = canonical(urljoin(company.career_url, row["href"]))
            if urlsplit(url).hostname != "www.optiver.com" or url in seen:
                raise SourceError("Optiver repeated/off-domain public detail")
            seen.add(url)
            http.seen_count = len(seen)
            if not potential_role(row["title"], company.name) or not INDIA.search(row["location"]):
                continue
            final, raw = http.get(url)
            postings = [p for script in Page(raw).scripts for p in job_postings(script)]
            matched = [p for p in postings if text(p.get("title", "")) == row["title"]]
            if len(matched) != 1:
                incomplete(http, "Optiver exact job ID/JobPosting metadata unavailable: " + url)
                continue
            try:
                job = structured_job(company, matched[0], final)
            except SourceError as exc:
                incomplete(http, str(exc))
                continue
            if not INDIA.search(job.location):
                incomplete(http, "Optiver list/detail India location mismatch: " + url)
                continue
            job.source_kind = "optiver"
            jobs.append(job)
        offset += len(rows)
    if len(seen) != total:
        raise SourceError("Optiver unique listing count mismatch")
    return jobs, source


def juspay(company, http):
    source = "https://joinus.juspay.in/api/careerJobOpening?limit=1000&isGlobal=true"
    data = http.json(source)
    if not isinstance(data.get("allJobs"), list) or not isinstance(data.get("summary"), dict):
        raise SourceError("Juspay published API schema changed")
    jobs = []
    progress(http, jobs, source)
    http.enumerated = http.seen_count = len(data["allJobs"])
    incomplete(http, "Juspay's published global-flag API returns {} rows, summary.count={}, "
                "summary.totalCount={}; a total-checked India/regional inventory is not exposed by "
                "this published widget, so zero rows are not treated as no India openings"
                .format(len(data["allJobs"]), data["summary"].get("count"),
                        data["summary"].get("totalCount")), "incomplete_enumeration")
    return jobs, source


def verify_inventory(job, http):
    if job.source_kind == "goldman":
        detail = goldman_role(http, job.job_id)
        update_goldman(job, detail)
        if (detail.get("roleId") != urlsplit(job.url).path.rsplit("/", 1)[-1]
                or detail.get("status") != "POSTED" or detail.get("applyActive") is not True
                or not admissible(job)):
            return False
        target = detail["externalSource"]["externalApplicationUrl"]
        if not re.search(r"(?<!\d)" + re.escape(job.job_id) + r"(?!\d)", target):
            return False
        final, raw = http.get(job.url)
        apply_final, apply_raw = http.get(target)
        return (canonical(final) == canonical(job.url) and still_open(raw)
                and canonical(apply_final) == canonical(target) and still_open(apply_raw))
    final, raw = http.get(job.url)
    value = next_props(raw).get("jobData", {})
    if (str(value.get("id")) != job.job_id or value.get("displayName") != job.title
            or value.get("activeOnJobsListing") is not True):
        return False
    current = deshaw_job(http.company, value, final)
    if current.rejection or not admissible(current):
        return False
    links = {urljoin(final, link) for link, label in Page(raw).anchor_links
             if label.lower() == "apply now" and urlsplit(link).hostname in http.company.trusted_hosts}
    if len(links) != 1:
        return False
    _, application = http.get(links.pop())
    return (canonical(final) == canonical(job.url) and still_open(raw) and still_open(application)
            and Page(application).has_form and job.title in text(application)
            and bool(re.search(r"(?<!\d)" + re.escape(job.job_id) + r"(?!\d)", application)))


READERS = {"kula": kula, "jibe": jibe, "goldman": goldman, "deshaw": deshaw,
           "quadeye": quadeye, "optiver": optiver, "juspay": juspay,
           "ibm_keyword": ibm_keyword, "ibm": ibm_keyword}
