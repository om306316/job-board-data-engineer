"""Scrub contact addresses and credential-shaped strings from operational output."""
import re


EMAIL = re.compile(r"[\w.!#$%&'*+/=?^`{|}~-]{1,128}(?:@|%40)[\w.-]+\.[a-z]{2,}", re.I)
QUERY_SECRET = re.compile(r"([?&](?:access_token|id_token|token|key|api_key|signature|sig|"
                          r"credential|x-amz-signature|x-amz-credential|code)=)[^&\s#\"<>]+", re.I)
BEARER = re.compile(r"\bBearer\s+[A-Za-z0-9._~+/\-=]+", re.I)


def public_text(value):
    if "@" in value or "%40" in value:
        value = EMAIL.sub("[address]", value)
    return BEARER.sub("Bearer [redacted]", QUERY_SECRET.sub(r"\1[redacted]", value))


def public_fields(value):
    if isinstance(value, dict):
        return {key: public_fields(item) for key, item in value.items()}
    if isinstance(value, list):
        return [public_fields(item) for item in value]
    return public_text(value) if isinstance(value, str) else value
