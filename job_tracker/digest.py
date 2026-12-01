import html
import re
from datetime import datetime, timedelta, timezone

from .models import canonical, data_engineering_title
from .profile import classify


def local_date():
    return datetime.now(timezone(timedelta(hours=5, minutes=30))).date().isoformat()


def rank(job):
    preferred = bool(re.search(
        r"bengaluru|bangalore|hyderabad|pune|gurgaon|gurugram|noida|delhi|mumbai|chennai",
        job.location, re.I))
    backend = bool(re.search(r"backend|back.end|full.stack", job.title, re.I))
    return (-job.fit_score, -int(preferred), -int(backend), job.company, job.title, job.job_id)


def description(job):
    sentences = re.split(r"(?<=[.!?])\s+", job.description)
    technical = [s for s in sentences if re.search(
        r"\b(api|apis|backend|distributed|database|java|python|golang|c\+\+|"
        r"kubernetes|react|typescript|microservices|platform|software|services)\b", s, re.I)]
    return " ".join(technical[:2])[:450] or "Technical description unavailable"


def render(jobs, date=None):
    jobs = [job for job in jobs if not data_engineering_title(job.title)]
    if not jobs:
        return None
    jobs = sorted(jobs, key=rank)
    date = date or local_date()
    count = len(jobs)
    companies = len({job.company for job in jobs})
    subject = "New SDE2 Job Openings in India \u2013 {} \u2013 {}".format(date, count)
    esc = lambda value: html.escape(str(value), quote=True)
    pieces = [
        "<h2>New openings for today</h2>",
        "<p>{} new openings across {} companies.</p>".format(count, companies),
        "<p>Newly discovered is not necessarily newly posted; the initial run is a baseline. "
        "Unknown metadata is labelled unavailable. Coverage failures are recorded separately.</p>",
    ]
    for job in jobs:
        classify(job)
    for label, fit in (("Strong fits", "strong"), ("Other openings aligning", "aligned")):
        group = [job for job in jobs if job.fit == fit]
        pieces.append("<h3>{}</h3>".format(label))
        if not group:
            pieces.append("<p>No new openings in this group.</p>")
        else:
            pieces.extend(table(group, esc))
    return {"subject": subject, "body": {"contentType": "HTML", "content": "".join(pieces)},
            "job_count": count, "company_count": companies, "date": date}


def table(jobs, esc):
    pieces = ["<table><thead><tr>"]
    for column in ("Company", "Job Title", "Location", "Experience", "Posted Date", "Job ID", "Apply Link"):
        pieces.append("<th>{}</th>".format(column))
    pieces.append("</tr></thead><tbody>")
    for job in jobs:
        pieces.append("<tr>")
        location = job.location + (" (" + job.arrangement + ")" if job.arrangement else "")
        for value in (job.company, job.title, location, job.experience or "Unavailable",
                      job.posted or "Unavailable", job.job_id):
            pieces.append("<td>{}</td>".format(esc(value)))
        pieces.append('<td><a href="{}">Apply</a></td></tr>'.format(esc(canonical(job.url))))
        pieces.append('<tr><td colspan="7">Work arrangement: {}. {}. '
                      'Updated: {}. Technology fit: {}/100; matched skills: {}. '
                      'Eligibility evidence: {}</td></tr>'.format(
                          esc(job.arrangement or "Unavailable"), esc(description(job)),
                          esc(job.updated or "Unavailable"), job.fit_score,
                          esc(", ".join(job.matched_skills) or "No keyword matches"),
                          esc("; ".join(job.evidence)) +
                          " Fit: {}. {}".format(esc(job.fit), esc("; ".join(job.fit_reasons)))))
    pieces.append("</tbody></table>")
    return pieces
