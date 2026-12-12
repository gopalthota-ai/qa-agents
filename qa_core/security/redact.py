"""Secret redaction for anything that leaves the sandbox as text: result messages, defect drafts, ledger entries, PR comments."""
from __future__ import annotations

import re

_PATTERNS: list[tuple[re.Pattern[str], str]] = [
    (re.compile(r"(?i)(bearer\s+)[A-Za-z0-9\-._~+/]+=*"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(['\"]?(?:authorization|x-api-key|api[-_]?key|cookie|set-cookie)['\"]?\s*[:=]\s*['\"]?)[^'\",}\s]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(['\"]?(?:password|passwd|secret|token|access_token|refresh_token|client_secret|private_key)['\"]?\s*[:=]\s*['\"]?)[^'\",}\s]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)(password=|token=|key=|secret=)[^&\s'\"]+"), r"\1[REDACTED]"),
    (re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"), "[REDACTED_AWS_KEY]"),
    (re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{36,}\b"), "[REDACTED_GITHUB_TOKEN]"),
    (re.compile(r"\bsk-[A-Za-z0-9\-_]{20,}\b"), "[REDACTED_API_KEY]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"), "[REDACTED_JWT]"),
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"), "[REDACTED_PRIVATE_KEY]"),
    (re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://[^/\s:@]+:)[^@\s]+@"), r"\1[REDACTED]@"),
]


def redact(text: str) -> str:
    """Mask credentials and tokens in `text`; idempotent and safe on arbitrary input."""
    if not text:
        return text
    out = text
    for rx, repl in _PATTERNS:
        out = rx.sub(repl, out)
    return out


def contains_secret(text: str) -> bool:
    return redact(text) != text
