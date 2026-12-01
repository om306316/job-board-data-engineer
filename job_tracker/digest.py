import html
import re
from datetime import datetime, timedelta, timezone

from .eligibility import confirmed
from .models import canonical

IST = timezone(timedelta(hours=5, minutes=30))


def local_date():
    return datetime.now(IST).date().isoformat()


def rank(job):
    preferred = bool(re.search(
        r"bengaluru|bangalore|hyderabad|pune|gurgaon|gurugram|noida|delhi|mumbai|chennai",
        job.location, re.I))
    return (-job.fit_score, -int(preferred), job.company, job.title, job.job_id)


def dated(value):
    if not value:
        return None
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
            return datetime.fromisoformat(value).replace(tzinfo=IST)
        if "T" in value:
            stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
            return stamp.astimezone(IST) if stamp.tzinfo else None
        pattern = "%B %d %Y" if len(value.split()[0]) > 3 else "%b %d %Y"
        return datetime.strptime(value.replace(",", ""), pattern).replace(tzinfo=IST)
    except (ValueError, IndexError):
        return None


def description(job):
    sentences = re.split(r"(?<=[.!?])\s+", job.description)
    technical = [s for s in sentences if re.search(
        r"\b(data|pipelines?|etl|elt|sql|python|spark|pyspark|databricks|lakehouse|"
        r"orchestrat\w*|airflow|azure|schemas?|xdm|aep|ingest\w*|transform\w*)\b", s, re.I)]
    return " ".join(technical[:2])[:450] or "Technical description unavailable"


def render(jobs, date=None, discoveries=None):
    jobs = [job for job in jobs if confirmed(job)]
    if not jobs:
        return None
    date = date or local_date()
    discoveries = discoveries or {}
    count = len(jobs)
    companies = len({job.company for job in jobs})
    subject = "New Data Engineer Job Openings in India - {} - {}".format(date, count)
    esc = lambda value: html.escape(str(value), quote=True)
    pieces = [
        "<p>{} new openings across {} companies.</p>".format(count, companies),
        "<p>Companies: {}</p>".format(esc(", ".join(sorted({j.company for j in jobs})))),
        "<p>Newly discovered is not necessarily newly posted; the initial run is a baseline. "
        "Unknown metadata is labelled unavailable. Coverage failures are recorded separately.</p>",
    ]
    groups = {"New openings for today": [], "Strong fits": [], "Other openings aligning": []}
    for job in jobs:
        found = dated(discoveries.get((job.company, job.job_id)))
        posted = dated(job.posted)
        if posted and posted.date().isoformat() > date:
            posted = None
        ordering = posted or found
        group = ("New openings for today" if found and found.date().isoformat() == date else
                 "Strong fits" if job.fit == "strong" else "Other openings aligning")
        groups[group].append((-(ordering.timestamp() if ordering else 0), rank(job), job))
    for label, rows in groups.items():
        pieces.append("<h3>{}</h3>".format(label))
        if not rows:
            pieces.append("<p>No new openings in this group.</p>")
        else:
            pieces.extend(table([row[2] for row in sorted(rows, key=lambda row: row[:2])], esc, discoveries, date))
    return {"subject": subject, "body": {"contentType": "HTML", "content": "".join(pieces)},
            "job_count": count, "company_count": companies, "date": date}


def table(jobs, esc, discoveries, date):
    pieces = ["<table><thead><tr>"]
    for column in ("Company", "Job Title", "Location", "Experience", "Posted Date", "Job ID", "Apply Link"):
        pieces.append("<th>{}</th>".format(column))
    pieces.append("</tr></thead><tbody>")
    for job in jobs:
        pieces.append("<tr>")
        location = job.location + (" (" + job.arrangement + ")" if job.arrangement else "")
        posted = dated(job.posted)
        posted_label = job.posted if posted and posted.date().isoformat() <= date else "Unavailable"
        for value in (job.company, job.title, location, job.experience or "Unavailable",
                      posted_label, job.job_id):
            pieces.append("<td>{}</td>".format(esc(value)))
        pieces.append('<td><a href="{}">Apply</a></td></tr>'.format(esc(canonical(job.url))))
        pieces.append('<tr><td colspan="7">First discovered: {}. Work arrangement: {}. {}. '
                      'Updated: {}. Technology fit: {}/100; matched skills: {}. '
                      'Eligibility evidence: {}</td></tr>'.format(
                          esc(discoveries.get((job.company, job.job_id)) or "Unavailable"),
                          esc(job.arrangement or "Unavailable"), esc(description(job)),
                          esc(job.updated or "Unavailable"), job.fit_score,
                          esc(", ".join(job.matched_skills) or "No keyword matches"),
                          esc("; ".join(job.evidence)) +
                          " Fit: {}. {}".format(esc(job.fit), esc("; ".join(job.fit_reasons)))))
    pieces.append("</tbody></table>")
    return pieces
