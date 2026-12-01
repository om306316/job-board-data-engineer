"""Use mandatory qualifications, not wish lists, for experience and stack gaps."""
import re


PREFERENCE = re.compile(r"\b(?:preferred|desirable|optional|a plus|bonus)\b", re.I)
# Keep a trailing preference attached to its own qualification, not an adjoining minimum.
MIXED_CLAUSE_BREAK = re.compile(
    r",\s*(?=\d|with\b|including\b)|(?:,\s*|\s+)(?=(?:but|whereas|while)\b)"
    r"|(?<=\brequired)(?:,\s*|\s+(?:and|with)\s+)"
    r"|(?:,\s*(?:and\s+)?|\s+(?:and|with)\s+)(?=(?:\d+|[a-z]+)\s*\+?\s*(?:years?|yrs?)\b)", re.I)


def without_preferred(description):
    parts = re.split(r"\b(?:preferred|desired|bonus|optional)\s+(?:qualifications|requirements|skills|experience)\b"
                     r"|\bnice[- ]to[- ]have\b", description, maxsplit=1, flags=re.I)
    if len(parts) == 1:
        return description
    mandatory = re.search(r"\b(?:principal duties and responsibilities|key responsibilities|"
                          r"(?:minimum|basic|required|mandatory) (?:qualifications|requirements|skills))\b",
                          parts[1], re.I)
    return parts[0] + (" " + without_preferred(parts[1][mandatory.start():]) if mandatory else "")


def requirement_clauses(job):
    """Yield the original evidence sentence and each mandatory part of it."""
    structured = job.required_qualifications
    content = without_preferred(structured if structured is not None else job.description)
    heading = re.search(r"\b(?:basic|required|minimum|mandatory)\s+(?:qualifications|requirements|skills)\b",
                        content, re.I)
    content = content[heading.end():] if heading else content
    for sentence in re.split(r"[;\n]|(?<=[.!?])\s+", content):
        sentence = sentence.strip()
        preference_first = PREFERENCE.match(sentence)
        parts = (MIXED_CLAUSE_BREAK.split(sentence) if PREFERENCE.search(sentence)
                 else re.split(r",\s*(?=\d)", sentence))
        for part in parts:
            if preference_first and not re.search(r"\b(?:required|mandatory|must)\b|"
                                                  r"^(?:but|whereas|while)\b", part, re.I):
                continue
            if part.strip() and not PREFERENCE.search(part):
                yield sentence, part.strip()


def requirements(job):
    return "; ".join(part for _, part in requirement_clauses(job))
