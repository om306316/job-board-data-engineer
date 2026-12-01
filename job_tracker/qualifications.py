"""Use mandatory qualifications, not wish lists, for experience and stack gaps."""
import re


def without_preferred(description):
    parts = re.split(r"\b(?:preferred|desired|bonus|optional)\s+(?:qualifications|requirements|skills|experience)\b"
                     r"|\bnice[- ]to[- ]have\b", description, maxsplit=1, flags=re.I)
    if len(parts) == 1:
        return description
    mandatory = re.search(r"\b(?:principal duties and responsibilities|key responsibilities|"
                          r"(?:minimum|basic|required|mandatory) (?:qualifications|requirements|skills))\b",
                          parts[1], re.I)
    return parts[0] + (" " + without_preferred(parts[1][mandatory.start():]) if mandatory else "")


def requirements(job):
    structured = job.required_qualifications
    content = without_preferred(structured if structured is not None else job.description)
    heading = re.search(r"\b(?:basic|required|minimum|mandatory)\s+(?:qualifications|requirements|skills)\b",
                        content, re.I)
    content = content[heading.end():] if heading else content
    return "; ".join(s.strip() for s in re.split(r"[;\n]|(?<=[.!?])\s+|,\s*(?=\d)", content)
                     if not re.search(r"\b(preferred|desirable|optional|a plus|bonus)\b", s, re.I))
