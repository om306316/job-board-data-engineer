import re
from typing import Optional

from .models import Job, data_engineering_title
from .profile import classify, score


INDIA = re.compile(
    r"\b(india|bengaluru|bangalore|hyderabad|pune|gurugram|gurgaon|noida|"
    r"delhi(?: ncr)?|mumbai|chennai|kolkata|ahmedabad|kochi|coimbatore|"
    r"thiruvananthapuram|trivandrum|bhubaneswar|indore|jaipur|chandigarh)\b", re.I)
EXCLUDED = re.compile(
    r"\b(intern(?:ship)?s?|graduates?|new[- ]grads?|entry[- ]level|junior|fresher|"
    r"staff|principal|distinguished|lead|manager|director|"
    r"head|architect|apprentice)\b|\b(?:sde|engineer)\s*[- ]?(?:i|1)\b", re.I)
SOFTWARE = re.compile(
    r"\b(software|backend|back[- ]end|full[- ]?stack|platform|site reliability|devops|"
    r"cloud|application|data engineer|machine learning|ai engineer|"
    r"member (?:of )?technical staff|mts|sde(?:[- ]?(?:ii|2))?)\b", re.I)
LEVEL2 = re.compile(
    r"\bsde\s*[- ]?(?:ii|2)\b|\b(?:software|software dev(?:elopment)?|backend|"
    r"full[- ]?stack|platform)\s+engineer\s*[- ,]?(?:ii|2)\b", re.I)
NUMBER_WORDS = dict(zip(
    ("zero", "one", "two", "three", "four", "five", "six", "seven", "eight",
     "nine", "ten", "eleven", "twelve", "thirteen", "fourteen", "fifteen",
     "sixteen", "seventeen", "eighteen", "nineteen", "twenty"), range(21)))
NUMBER = r"(?:\d{1,2}|" + "|".join(NUMBER_WORDS) + ")"
YEARS = re.compile(
    r"\b(" + NUMBER + r")(?:\s*(?:-|\u2013|\u2014|to)\s*(" + NUMBER + r"))?"
    r"\s*(\+|plus|or more|minimum)?"
    r"\s*(?:years?|yrs?)(?:['\u2019])?(?:\s+(?:of|in))?\s+"
    r"(?:relevant\s+|related\s+|work\s+|professional\s+|hands[- ]on\s+|non-internship\s+)*"
    r"(?:experience|software|development|programming|(?:technical\s+)?engineering|"
    r"building|design(?:ing)?|architecture|coding|working|"
    r"[A-Za-z0-9+#./ -]{1,70}\bexperience\b)", re.I)
YEARS_BEFORE = re.compile(
    r"\b(?:minimum(?:\s+of)?|at least|(?:required\s+)?experience(?:\s+of)?)\s*[:=-]?\s*"
    r"(" + NUMBER + r")(?:\s*(?:-|\u2013|\u2014|to)\s*(" + NUMBER + r"))?"
    r"\s*(\+)?\s*(?:years?|yrs?)\b", re.I)
SPECIALTY = re.compile(
    r"\b(?:hardware|asic|firmware|embedded|silicon|rtl|verification engineer|"
    r"research scientist|data scien(?:tist|ce)|quality assurance|qa(?:[- ]only)?|sdet|"
    r"software (?:test|quality)|test engineer|engineer in test|test automation)\b", re.I)
OTHER_LEVEL = re.compile(r"\b(?:engineer|developer|sde|staff|mts)\s*[- ,]?(?:iii|iv|v|[3-9])\b", re.I)
SENIOR = re.compile(r"\b(?:senior|sr\.?)\b", re.I)
FINANCIAL_RANKS = frozenset((
    "Goldman Sachs", "JPMorgan Chase", "Morgan Stanley", "Deutsche Bank", "American Express",
    "Barclays", "HSBC", "Citi", "Wells Fargo", "BNP Paribas", "Standard Chartered",
    "Fidelity Investments", "BlackRock",
    "Tower Research Capital", "Graviton Research Capital", "Quadeye", "Optiver", "SIG", "D. E. Shaw",
))


def potential_role(title):
    masked = re.sub(r"\bmember (?:of )?technical staff\b", "software engineer", title, flags=re.I)
    return bool(not data_engineering_title(title) and SOFTWARE.search(title) and re.search(
        r"engineer|developer|\bsde|\bmts\b|technical staff", title, re.I)
        and not EXCLUDED.search(masked) and not SPECIALTY.search(title))


def without_preferred(description):
    parts = re.split(r"\b(?:preferred|desired|bonus)\s+(?:qualifications|requirements|skills|experience)\b"
                     r"|\bnice[- ]to[- ]have\b", description, maxsplit=1, flags=re.I)
    if len(parts) == 1:
        return description
    mandatory = re.search(r"\b(?:principal duties and responsibilities|key responsibilities|"
                          r"(?:minimum|basic|required) qualifications)\b", parts[1], re.I)
    return parts[0] + (" " + without_preferred(parts[1][mandatory.start():]) if mandatory else "")


def requirements(job):
    if job.required_qualifications is not None:
        return job.required_qualifications
    content = without_preferred(job.description)
    heading = re.search(r"\b(?:basic|required|minimum)\s+(?:qualifications|requirements)\b", content, re.I)
    return content[heading.end():] if heading else content


def experience(description: str) -> Optional[str]:
    matches = experience_matches(description)
    return "; ".join(dict.fromkeys(m.group(0) for m in matches)) or None


def experience_matches(description):
    return list(YEARS.finditer(description)) + list(YEARS_BEFORE.finditer(description))


def evaluate(job: Job, require_verified=True) -> bool:
    job.evidence = []
    job.rejection = None
    job.tier = "excluded"
    job.minimum_experience = None
    job.fit_score = 0
    job.matched_skills = []
    job.fit = "aligned"
    job.fit_reasons = []

    def reject(reason):
        job.rejection = reason
        return False

    masked_level = re.sub(r"member (?:of )?technical staff", "software engineer", job.level or "", flags=re.I)
    if not potential_role(job.title) or EXCLUDED.search(masked_level):
        return reject("Not a software/backend/full-stack/platform engineering role")
    if OTHER_LEVEL.search(job.title) or (job.level and OTHER_LEVEL.search(job.level)):
        return reject("Explicit different level; no verified SDE2 mapping")
    primary = without_preferred(job.description)
    designation = (
        r"\b(?:as (?:an?|the)|we are (?:seeking|looking for|hiring)|"
        r"this (?:role|position) (?:is|requires))\s+"
        r"(?:(?:an?|experienced|passionate|skilled|senior|talented|motivated|and)\s+){0,8}"
        r"(?:embedded(?:\s+(?:linux|software|systems)){0,2}|firmware|hardware|asic|rtl|"
        r"qa|quality assurance|test automation)\s+(?:engineers?|developers?)\b")
    duties = (
        r"\b(?:develop(?:ment|ing)?|design(?:ing)?|implement(?:ing|ation)?)"
        r"(?:\s+(?:and|of|a|the|low[- ]level|new|system|cpu|boot)){0,6}\s+firmware\b"
        r"(?!\s+(?:tools?|infrastructure|frameworks?|services?))|"
        r"\bexperience\s+(?:with|in|of)\s+embedded (?:software|linux|systems)\b"
        r"(?!\s+(?:development\s*,?\s*)?or\b)|"
        r"\b(?:performs?|conducts?|executes?)\b.{0,60}\b(?:pre[- ]|post[- ])?silicon verification\b")
    if re.search(designation, primary, re.I) or re.search(duties, primary, re.I):
        return reject("Explicit unrelated primary specialty or mandatory embedded experience")
    if job.country and job.country.upper() not in ("IN", "IND", "INDIA"):
        return reject("Explicit country is outside India")
    if not re.search(r"\bindia\b", job.location, re.I) and re.search(
            r"\b(pakistan|canada|united states|usa|united kingdom|singapore|australia)\b",
            job.location, re.I):
        return reject("Location names an outside-India country")
    if not INDIA.search(job.location) and (job.country or "").upper() not in ("IN", "IND", "INDIA"):
        return reject("India location unverified; remote alone is insufficient")
    job.evidence.append("Official location: " + job.location)
    job.experience = experience(requirements(job))
    years = experience_matches(requirements(job))
    job.minimum_experience = max(
        (NUMBER_WORDS[m.group(1).lower()] if m.group(1).lower() in NUMBER_WORDS
         else int(m.group(1)) for m in years), default=None)
    if job.minimum_experience is not None and job.minimum_experience > 4:
        return reject("Required experience minimum exceeds 4 years")
    if job.minimum_experience == 0:
        return reject("Experience requirements indicate entry-level")
    if re.search(r"\b(part[- ]time|contract(?:or)?|temporary|internship)\b",
                 job.employment or "", re.I):
        return reject("Not full-time")
    fulltime = re.search(r"\bfull[\s_-]*time\b", job.employment or "", re.I)
    description_type = re.search(
        r"^\s*full[\s_-]*time\b|\b(?:employment|job) (?:type|schedule)\s*[:=-]\s*full[\s_-]*time\b|"
        r"\bthis (?:is|role|position)\b.{0,40}\bfull[\s_-]*time\b", job.description, re.I)
    if not fulltime and not description_type:
        return reject("Full-time employment unavailable")
    job.evidence.append("Explicit full-time employment")
    level = LEVEL2.search(job.title)
    metadata_level = re.search(r"\b(mid[- ]level|intermediate|sde\s*2|engineer\s*ii)\b",
                               job.level or "", re.I)
    # Corporate banking/trading ranks are not portable software-engineering levels.
    rank_review = job.company in FINANCIAL_RANKS and (
        not (level or metadata_level) or re.search(
            r"\b(?:vice president|v\.?p\.?|a\.?v\.?p\.?)\b",
            job.title + " " + (job.level or ""), re.I))
    review = bool(rank_review)
    if job.minimum_experience is not None:
        job.evidence.append("Stated required minimum: {} years (target up to 4)".format(job.minimum_experience))
    elif (level or metadata_level) and not SENIOR.search(job.title):
        job.evidence.append("Explicit level: " + (level.group(0) if level else job.level))
    else:
        review = True
    if require_verified and not job.verified:
        return reject("Live application acceptance unverified")
    if job.verified:
        job.evidence.append("Live official application page verified")
    score(job)
    if not job.arrangement:
        match = re.search(
            r"\b(?:this role|this position|work arrangement|working model|work location)"
            r".{0,35}\b(hybrid|on[- ]site|remote)\b", job.description, re.I)
        job.arrangement = match.group(1) if match else None
    job.tier = "needs_review" if review else "confirmed"
    classify(job)
    if review:
        job.rejection = ("Needs review: banking/trading rank has no explicit SDE2-equivalent mapping"
                         if rank_review else "Needs review: stated required experience unavailable")
        return False
    return True
