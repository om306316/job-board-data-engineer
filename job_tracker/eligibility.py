import re
from typing import Optional

from .models import Job
from .profile import classify, score
from .qualifications import requirements, without_preferred


INDIA = re.compile(
    r"\b(india|bengaluru|bangalore|hyderabad|pune|gurugram|gurgaon|noida|"
    r"delhi(?: ncr)?|mumbai|chennai|kolkata|ahmedabad|kochi|coimbatore|"
    r"thiruvananthapuram|trivandrum|bhubaneswar|indore|jaipur|chandigarh)\b", re.I)
EXCLUDED = re.compile(
    r"\b(intern(?:ship)?s?|graduates?|new[- ]grads?|entry[- ]level|junior|fresher|"
    r"staff|principal|distinguished|lead|manager|director|"
    r"head|architect|apprentice)\b|\b(?:sde|engineer|developer|level)\s*[- ]?(?:i|1)\b", re.I)
DIRECT = re.compile(r"\bdata[\s-]+engineers?(?=\b|2\b)", re.I)
ENGINEERING = re.compile(r"\b(?:engineers?(?:[1-9])?|engineering|developers?|programmers?|"
                         r"member of technical staff|mts|sde(?:[- ]?(?:ii|2))?)\b", re.I)
LEVEL2 = re.compile(r"\b(?:engineer|developer|sde)\s*[- ,]?(?:ii|2)\b|\bintermediate\b", re.I)
ROLE_OBJECT = (r"(?:\b(?:data|etl|elt|ingestion|streaming|batch|warehouse|lakehouse|transformation)"
               r"[\s-]+(?:\w+[\s-]+){0,2}(?:pipelines?|workflows?|jobs?|processes?)\b|"
               r"\b(?:etl|elt|xdm schemas?|data ingestion|data transformations?|"
               r"data warehouses?|data marts?|lakehouses?)\b)")
ACTION = (r"\b(?:build(?:ing)?|design(?:ing)?|develop(?:ing)?|maintain(?:ing)?|operat(?:e|ing)|"
          r"implement(?:ing)?|orchestrat(?:e|ing)|optimi[sz](?:e|ing)|monitor(?:ing)?|own(?:ing)?|"
          r"creat(?:e|ing)|automate|deploy|model|transform)\b")
DUTY = re.compile(ACTION + r"[^.!?;]{0,85}?" + ROLE_OBJECT, re.I)
MODEL_DUTY = re.compile(ACTION + r"[^.!?;]{0,65}\b(?:data models?|dimensional models?|"
                        r"transformations?|analytics models?)\b", re.I)
MODEL_OPS = re.compile(r"\b(?:orchestrat\w*|data quality|production|incremental|data tests?)\b", re.I)
LEADERSHIP = re.compile(r"\b(?:manage|supervise|lead|hire)\s+(?:and\s+\w+\s+)?(?:a |the |our )?"
                        r"(?:teams?|engineers|direct reports)|\bpeople management\b", re.I)
UNRELATED = re.compile(r"\b(?:data analyst|bi analyst|business (?:intelligence )?analyst|"
                       r"data scien(?:tist|ce)|machine learning|ml research|dba|database administrator|"
                       r"data entry|help[- ]?desk|technical support|support engineer|dashboard developer|"
                       r"front[- ]?end|ui developer)\b", re.I)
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
    r"building|design(?:ing)?|architecture|coding|working|data engineering|"
    r"etl|elt|python|sql|pyspark|spark|databricks|azure|airflow|data pipelines?|"
    r"[A-Za-z0-9+#./ -]{1,70}\bexperience\b)", re.I)
YEARS_BEFORE = re.compile(
    r"\b(?:minimum(?:\s+of)?|at least|(?:required\s+)?experience(?:\s+of)?)\s*[:=-]?\s*"
    r"(" + NUMBER + r")(?:\s*(?:-|\u2013|\u2014|to)\s*(" + NUMBER + r"))?"
    r"\s*(\+)?\s*(?:years?|yrs?)\b", re.I)
SPECIALTY = re.compile(
    r"\b(?:hardware|asic|firmware|embedded|silicon|rtl|verification engineer|"
    r"research scientist|data scien(?:tist|ce)|quality assurance|qa(?:[- ]only)?|sdet|"
    r"software (?:test|quality)|test engineer|engineer in test|test automation)\b", re.I)
OTHER_LEVEL = re.compile(r"\b(?:engineer|developer|sde|staff|mts|level)\s*[- ,]?"
                         r"(?:iii|iv|v|vi{1,3}|ix|x|[3-9]|\d{2,})\b", re.I)
SENIOR = re.compile(r"\b(?:senior|sr\.?)\b", re.I)
FINANCIAL_RANKS = frozenset((
    "Goldman Sachs", "JPMorgan Chase", "Morgan Stanley", "Deutsche Bank", "American Express",
    "Barclays", "HSBC", "Citi", "Wells Fargo", "BNP Paribas", "Standard Chartered",
    "Fidelity Investments", "BlackRock",
    "Tower Research Capital", "Graviton Research Capital", "Quadeye", "Optiver", "SIG", "D. E. Shaw",
))


def potential_role(title, company=None):
    masked = re.sub(r"\bmember (?:of )?technical staff\b", "engineer", title, flags=re.I)
    # This is an inventory prefilter, not a confirmation based on the title.
    bank_title = company in FINANCIAL_RANKS and re.fullmatch(
        r"(?:senior |assistant )?(?:analyst|associate|vice president|v\.?p\.?)", title.strip(), re.I)
    return bool((bank_title or ENGINEERING.search(title) or re.search(r"\b(?:etl|elt|pyspark|databricks|aep|"
                r"customer data platform|data platform|data integration)\b", title, re.I))
                and not (EXCLUDED.search(masked) or SPECIALTY.search(title) or UNRELATED.search(title)))


def pipeline_duty(description):
    sections = re.split(r"\b((?:key |job |primary )?responsibilities|what you(?:'ll| will) do|"
                        r"your (?:role|duties)|(?:basic |minimum |required )?qualifications|"
                        r"about (?:us|our company|the company)|who we are|benefits)\s*:?", description, flags=re.I)
    content = sections[0] + ". " + ". ".join(body for heading, body in zip(sections[1::2], sections[2::2])
                  if re.search(r"responsibilities|what you|your ", heading, re.I))
    for sentence in re.split(r"[.!?;\n]", content):
        if re.search(r"\b(?:our (?:company|clients|platform|products?|customers) (?:builds?|"
                     r"develops?|offers?|enables?|helps?)|we (?:help|enable)|partner(?:ing)? with|"
                     r"collaborat\w* with|experience (?:in |with )?(?:building|developing))\b", sentence, re.I):
            continue
        if DUTY.search(sentence) or (MODEL_DUTY.search(sentence) and MODEL_OPS.search(content)):
            return True
    return False


def confirmed(job):
    """Recheck stored evidence without promoting a rejected row or a review candidate."""
    return bool(job.verified and job.tier == "confirmed" and not job.rejection and evaluate(job))


def experience(description: str) -> Optional[str]:
    clauses = re.split(r";|\n|(?<=[.!?])\s+", description)
    return "; ".join(dict.fromkeys(s.strip() for s in clauses if experience_matches(s))) or None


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
    if not potential_role(job.title, job.company) or EXCLUDED.search(masked_level):
        return reject("Excluded role family, leadership or entry level")
    if OTHER_LEVEL.search(job.title) or (job.level and OTHER_LEVEL.search(job.level)):
        return reject("Explicit different level; no verified intermediate-equivalent mapping")
    primary = without_preferred(job.description)
    duties = pipeline_duty(primary)
    direct = DIRECT.search(job.title) and not re.search(r"\b(?:software|backend|full[- ]?stack)\b", job.title, re.I)
    if not direct and not duties:
        return reject("No evidence of hands-on data pipeline or production transformation responsibilities")
    if LEADERSHIP.search(primary):
        return reject("People/team leadership responsibilities")
    if not duties and re.search(r"\b(?:build|create|design|develop|maintain)\s+(?:\w+\s+){0,3}"
                                r"(?:dashboards?|web applications?|backend (?:services|apis))\b", primary, re.I):
        return reject("Responsibilities describe a different primary role")
    designation = (
        r"\b(?:as (?:an?|the)|we are (?:seeking|looking for|hiring)|"
        r"this (?:role|position) (?:is|requires))\s+"
        r"(?:(?:an?|experienced|passionate|skilled|senior|talented|motivated|and)\s+){0,8}"
        r"(?:embedded(?:\s+(?:linux|software|systems)){0,2}|firmware|hardware|asic|rtl|"
        r"qa|quality assurance|test automation)\s+(?:engineers?|developers?)\b")
    unrelated_duties = (
        r"\b(?:develop(?:ment|ing)?|design(?:ing)?|implement(?:ing|ation)?)"
        r"(?:\s+(?:and|of|a|the|low[- ]level|new|system|cpu|boot)){0,6}\s+firmware\b"
        r"(?!\s+(?:tools?|infrastructure|frameworks?|services?))|"
        r"\bexperience\s+(?:with|in|of)\s+embedded (?:software|linux|systems)\b"
        r"(?!\s+(?:development\s*,?\s*)?or\b)|"
        r"\b(?:performs?|conducts?|executes?)\b.{0,60}\b(?:pre[- ]|post[- ])?silicon verification\b")
    if re.search(designation, primary, re.I) or re.search(unrelated_duties, primary, re.I):
        return reject("Explicit unrelated primary specialty or mandatory embedded experience")
    if job.country and job.country.upper() not in ("IN", "IND", "INDIA"):
        return reject("Explicit country is outside India")
    if not re.search(r"\bindia\b", job.location, re.I) and re.search(
            r"\b(pakistan|canada|united states|usa|united kingdom|singapore|australia)\b",
            job.location, re.I):
        return reject("Location names an outside-India country")
    if not INDIA.search(job.location) and (job.country or "").upper() not in ("IN", "IND", "INDIA"):
        return reject("India location unverified; remote alone is insufficient")
    job.evidence.append("Hands-on data pipeline or transformation duties" if duties else "Explicit Data Engineer title")
    job.evidence.append("Official location: " + job.location)
    mandatory = requirements(job)
    job.experience = experience(mandatory)
    years = experience_matches(mandatory)
    job.minimum_experience = max(
        (NUMBER_WORDS[m.group(1).lower()] if m.group(1).lower() in NUMBER_WORDS
         else int(m.group(1)) for m in years), default=None)
    if job.minimum_experience is not None and job.minimum_experience > 4:
        return reject("Required experience minimum exceeds 4 years")
    if re.search(r"(?:\bmore than|\bover|>)\s*(?:4|four)\s*(?:years?|yrs?)\b", mandatory, re.I):
        return reject("Required experience minimum exceeds 4 years")
    if job.minimum_experience == 0:
        return reject("Experience requirements indicate entry-level")
    if (re.search(r"\b(part[-_ ]time|contract(?:or)?|temporary|internship|not full[-_ ]time)\b",
                  job.employment or "", re.I) or re.search(
            r"\b(?:not (?:a )?full[- ]time|full[- ]time contract|"
            r"(?:job type|employment type)\s*[:=-]\s*(?:part[- ]time|contract|temporary))\b", primary, re.I)):
        return reject("Not full-time")
    fulltime = re.search(r"\bfull[\s_-]*time\b", job.employment or "", re.I)
    description_type = re.search(
        r"^\s*full[\s_-]*time\b|\b(?:employment|job) (?:type|schedule)\s*[:=-]\s*full[\s_-]*time\b|"
        r"\bthis (?:is|role|position)\b.{0,40}\bfull[\s_-]*time\b", job.description, re.I)
    if not fulltime and not description_type:
        return reject("Full-time employment unavailable")
    job.evidence.append("Explicit full-time employment")
    level = LEVEL2.search(job.title)
    metadata_level = re.search(r"\b(mid[- ]level|intermediate|(?:engineer|sde)\s*(?:ii|2))\b",
                               job.level or "", re.I)
    # Corporate banking/trading ranks are not portable engineering levels.
    rank_review = job.company in FINANCIAL_RANKS and (
        not (level or metadata_level) or re.search(
            r"\b(?:vice president|v\.?p\.?|a\.?v\.?p\.?)\b",
            job.title + " " + (job.level or ""), re.I))
    senior_ambiguous = SENIOR.search(job.title) and not duties
    review = bool(rank_review or senior_ambiguous)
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
        job.rejection = ("Needs review: banking/trading rank lacks verified intermediate engineering equivalence"
                         if rank_review else "Needs review: senior hands-on scope unavailable"
                         if senior_ambiguous else "Needs review: stated required experience unavailable")
        job.fit_reasons.append(job.rejection)
        return False
    return True
