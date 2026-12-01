"""Technology-fit signals only; no resume identity or employment history."""
import re
from .models import data_engineering_title

SKILLS = (
    ("C#", r"(?<!\w)c#|c sharp", 12),
    (".NET", r"\.net\b|asp\.net|dotnet", 12),
    ("C++", r"(?<!\w)c\+\+", 8),
    ("TypeScript", r"\btypescript\b", 10),
    ("JavaScript", r"\bjavascript\b", 6),
    ("React", r"\breact(?:js|\.js)\b|(?-i:\bReact\b)", 8),
    ("Node.js", r"\bnode(?:\.js|js)\b", 8),
    ("REST/APIs", r"\brest(?:ful)?\b|\bapis?\b", 8),
    ("Python", r"\bpython\b", 6),
    ("SQL", r"\bsql\b|postgres(?:ql)?|mysql", 6),
    ("MongoDB", r"\bmongodb\b", 6),
    ("Kusto/telemetry", r"\bkusto\b|\bkql\b|\btelemetry\b", 8),
    ("Azure DevOps/CI/CD", r"azure devops|\bci[/ -]?cd\b|continuous (?:integration|delivery)", 6),
    ("Git", r"\bgit\b", 2),
    ("Generative AI/Copilot", r"generative ai|github copilot|prompt engineering|\bllms?\b", 8),
    ("Reliability", r"live[- ]site|production reliability|observability|on[- ]call", 6),
    ("Security/abuse", r"abuse|fraud|threat|application security", 6),
    ("Billing/payments/commerce", r"billing|subscriptions?|payments?|commerce|partner integrations?", 10),
    ("System design", r"system design|architecture|design patterns", 6),
    ("Java/Spring", r"\bjava\b|spring boot", 4),
    ("Go", r"\bgolang\b|\bgo (?:language|programming)\b|"
           r"(?-i:\bGo\b)(?=\s*(?:[,/|)]|and\b|or\b|services\b|backend\b|stack\b))", 4),
    ("Cloud", r"\bazure\b|\baws\b|\bgcp\b|cloud services", 4),
    ("Microservices/distributed systems", r"microservices|distributed systems", 6),
    ("Kafka/Redis", r"\bkafka\b|\bredis\b", 4),
    ("Kubernetes", r"\bkubernetes\b|\bk8s\b", 4),
)

SEARCH_TERMS = (
    "Software Engineer II", "Software Engineer", "Senior Software Engineer",
    "Software Development Engineer", "Backend", "Full stack", "Member of Technical Staff",
    ".NET", "C#", "C++", "TypeScript", "React", "Node.js", "REST", "Python", "SQL",
    "MongoDB", "Kusto", "Azure DevOps", "Copilot", "Generative AI", "Java", "Spring Boot",
    "Go", "Azure", "AWS", "GCP", "microservices", "distributed systems", "Kafka",
    "Redis", "Kubernetes", "LLM", "billing", "payments",
    "JavaScript", "REST API", "KQL", "telemetry", "CI/CD", "Git",
    "prompt engineering", "system design", "security", "abuse",
    "production reliability", "live site", "subscriptions", "commerce", "partner integrations",
)


def score(job):
    if data_engineering_title(job.title):
        job.matched_skills, job.fit_score = [], 0
        return
    content = job.title + " " + job.description
    matched = [(name, weight) for name, pattern, weight in SKILLS if re.search(pattern, content, re.I)]
    job.matched_skills = [name for name, _ in sorted(matched, key=lambda item: -item[1])]
    job.fit_score = min(100, sum(weight for _, weight in matched))


def classify(job):
    skills = set(job.matched_skills)
    core = {".NET", "C#"}.issubset(skills) or {"TypeScript", "React", "Node.js"}.issubset(skills)
    services = bool(skills & {"REST/APIs", "Microservices/distributed systems"})
    job.fit = "strong" if (job.verified and job.tier == "confirmed" and core and services
                           and job.fit_score >= 55 and job.minimum_experience is not None
                           and 1 <= job.minimum_experience <= 3) else "aligned"
    job.fit_reasons = ["Posting mentions " + name for name in job.matched_skills[:4]]
    if job.minimum_experience is not None:
        job.fit_reasons.append("Stated required minimum: {} years".format(job.minimum_experience))
    if not job.fit_reasons:
        job.fit_reasons = ["Verified eligible software role; specific technology overlap unavailable"]
