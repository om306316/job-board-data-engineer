"""Deterministic posting overlap, not qualification or hiring probability."""
import re

from .qualifications import requirements, without_preferred


SEARCH_TERMS = (
    "Data Engineer", "Data Engineering", "Data Platform", "ETL", "ELT", "Data Pipeline",
    "Analytics Engineer", "Big Data", "Data Integration", "Databricks", "PySpark",
    "Spark", "Azure Data Factory", "Airflow", "Lakehouse", "Adobe Experience Platform",
    "Customer Data Platform", "XDM",
)

# Labels describe what the non-identifying profile supports, not expertise in every product feature.
SKILLS = (
    ("Azure", r"\bazure\b|\bazure data factory\b|\badf\b", 9),
    ("Databricks", r"\bdatabricks\b", 12),
    ("Spark/PySpark", r"\b(?:pyspark|(?:apache )?spark(?: sql)?)\b", 11),
    ("SQL", r"\bsql\b", 8),
    ("Python", r"\bpython\b", 8),
    ("Azure Data Factory", r"\bazure data factory\b|\badf\b", 12),
    ("Airflow", r"\bairflow\b", 7),
    ("ETL/ELT", r"\b(?:etl|elt)\b|extract[, -]+transform[, -]+load", 12),
    ("Delta Lake/lakehouse", r"\b(?:delta lake|lakehouse)\b", 8),
    ("Orchestration", r"\borchestrat\w*\b", 6),
    ("Data modeling", r"\b(?:data|dimensional) model(?:s|l?ing)?\b", 6),
    ("Data quality", r"\b(?:data quality|data validation|validate data|validation checks)\b", 7),
    ("Pipeline operations", r"\b(?:production data pipelines?|pipeline (?:monitoring|recovery|"
                            r"optimiza?tion)|batch processing|near[- ]real[- ]time processing)\b", 9),
    ("AEP", r"\b(?:adobe experience platform|aep)\b", 8),
    ("AJO", r"\b(?:adobe journey optimizer|ajo)\b", 5),
    ("XDM", r"\b(?:xdm|experience data model)\b", 7),
    ("Microsoft Fabric", r"\b(?:microsoft|ms) fabric\b", 4),
    ("C++", r"(?<!\w)c\+\+(?!\+)", 2),
)
GAP_SKILLS = (
    ("AWS", r"\b(?:aws|amazon web services)\b"), ("GCP", r"\b(?:gcp|google cloud)\b"),
    ("Kafka", r"\bkafka\b"), ("Snowflake", r"\bsnowflake\b"), ("dbt", r"\bdbt\b"),
    ("advanced Fabric features", r"\b(?:onelake|direct lake|fabric real[- ]time intelligence)\b"),
)
STACK_TERM = re.compile("|".join([pattern for _, pattern, _ in SKILLS] +
                                 [pattern for _, pattern in GAP_SKILLS]), re.I)


def score(job):
    content = job.title + " " + without_preferred(job.description) + " " + requirements(job)
    hits = [(n, w) for n, pattern, w in SKILLS if re.search(pattern, content, re.I)]
    job.matched_skills = [n for n, _ in sorted(hits, key=lambda hit: -hit[1])]
    job.fit_score = min(100, sum(w for _, w in hits))


def skill_items(clause):
    for item in re.split(r",|\band\b", clause, flags=re.I):
        start = 0
        for join in re.finditer(r"\b(?:with|alongside|plus)\b", item, re.I):
            # "SQL or Python with Kafka" adds a requirement; "Azure or experience with AWS" does not.
            last_option = re.split(r"\bor\b", item[start:join.start()], flags=re.I)[-1]
            if STACK_TERM.search(last_option):
                yield item[start:join.start()]
                start = join.end()
        yield item[start:]


def mandatory_gaps(job):
    text = requirements(job)
    headed = job.required_qualifications is not None or re.search(
        r"\b(?:basic|required|minimum|mandatory) (?:qualifications|requirements|skills)\b", job.description, re.I)
    gaps = set()
    for clause in re.split(r"[.;\n]", text):
        if not (headed or re.search(r"\b(?:must|required|mandatory|proficien\w*|experience (?:with|in))\b", clause, re.I)):
            continue
        for item in skill_items(clause):
            # "SQL and AWS or GCP" still has an unsupported cloud requirement;
            # "SQL and Azure or AWS" offers a supported alternative.
            if re.search(r"\bor\b", item, re.I) and any(
                    re.search(pattern, item, re.I) for _, pattern, _ in SKILLS):
                continue
            missing = [name for name, pattern in GAP_SKILLS if re.search(pattern, item, re.I)]
            if missing and re.search(r"\bor\b", item, re.I):
                gaps.add(" or ".join(missing))
            else:
                gaps.update(missing)
    return sorted(gaps)


def classify(job):
    skills = set(job.matched_skills)
    compute = bool(skills & {"SQL", "Python", "Spark/PySpark"})
    platform = bool(skills & {"Databricks", "Azure Data Factory", "Airflow", "Delta Lake/lakehouse", "AEP"})
    pipeline = bool(skills & {"ETL/ELT", "Orchestration", "Data modeling", "Data quality", "Pipeline operations", "XDM"})
    gaps = mandatory_gaps(job)
    strong_stack = compute and platform and pipeline and job.fit_score >= 45
    job.fit = ("review" if job.tier == "needs_review" else "strong" if job.verified and job.tier == "confirmed"
               and strong_stack and job.minimum_experience in (1, 2, 3) and not gaps else "aligned")
    job.fit_reasons = ["Posting mentions " + name for name in job.matched_skills[:4]]
    if "Microsoft Fabric" in skills:
        job.fit_reasons.append("Microsoft Fabric is listed; advanced features are not evidenced")
    if job.minimum_experience == 4:
        job.fit_reasons.append("Stretch: 4 years required versus approximately 3 stated")
    elif job.minimum_experience is not None:
        job.fit_reasons.append("Stated required minimum: {} years".format(job.minimum_experience))
    else:
        job.fit_reasons.append("Required experience unavailable")
    if gaps:
        job.fit_reasons.append("Required but not evidenced by profile: " + ", ".join(gaps))
    if not skills:
        job.fit_reasons.append("No specific technology overlap evidenced")
    elif job.fit == "aligned" and not strong_stack:
        job.fit_reasons.append("Below the strong-fit gate for compute, platform and pipeline overlap")
