"""Shared SQL string heuristics (used by Python, TS and SQL analyzers)."""
from __future__ import annotations

import re

_READ = re.compile(r"\b(?:FROM|JOIN)\s+([A-Za-z_][A-Za-z0-9_\.]*)", re.IGNORECASE)
_WRITE = re.compile(r"\b(?:INSERT\s+INTO|UPDATE|DELETE\s+FROM|ALTER\s+TABLE|DROP\s+TABLE(?:\s+IF\s+EXISTS)?|TRUNCATE(?:\s+TABLE)?)\s+([A-Za-z_][A-Za-z0-9_\.]*)", re.IGNORECASE)
_CREATE = re.compile(r"\bCREATE\s+TABLE(?:\s+IF\s+NOT\s+EXISTS)?\s+([A-Za-z_][A-Za-z0-9_\.]*)\s*\((.*?)\);", re.IGNORECASE | re.DOTALL)
_SQL_HINT = re.compile(r"\b(SELECT|INSERT|UPDATE|DELETE|CREATE|ALTER|DROP|TRUNCATE)\b", re.IGNORECASE)
SENSITIVE = re.compile(r"(password|passwd|secret|token|ssn|social_security|card|cvv|iban|email|phone|dob|birth)", re.IGNORECASE)
_SKIP = {"sqlite_master", "sqlite_sequence", "information_schema", "pg_catalog", "dual", "select", "where", "values", "set", "and", "or", "on"}


# statement shapes, not keywords: prose such as "create monitors from its keywords" or "update a member's role" is not SQL
_SQL_SHAPE = re.compile(
    r"\bselect\b[\s\S]{1,400}?\bfrom\s+[A-Za-z_\"`\[]|\binsert\s+(?:or\s+\w+\s+)?into\s+[A-Za-z_\"`\[]|"
    r"\bupdate\s+[A-Za-z_\"`\[][\w.\"`\]]*\s+set\b|\bdelete\s+from\s+[A-Za-z_\"`\[]|"
    r"\b(?:create|alter|drop)\s+(?:temporary\s+)?table\b|\btruncate\s+(?:table\s+)?[A-Za-z_\"`\[]", re.IGNORECASE)
_PROSE = {"the", "a", "an", "its", "it", "this", "that", "these", "those", "their", "your", "our", "his", "her", "my", "each", "all",
          "any", "some", "every", "which", "what", "there", "here", "them", "him", "me", "us", "you", "one", "both"}


def looks_like_sql(s: str) -> bool:
    return bool(_SQL_HINT.search(s)) and _SQL_SHAPE.search(s) is not None


def _clean(name: str) -> str:
    return name.split(".")[-1].strip('"`[]').lower()


def tables_in(sql: str) -> tuple[set[str], set[str]]:
    reads = {_clean(m) for m in _READ.findall(sql)} - _SKIP - _PROSE
    writes = {_clean(m) for m in _WRITE.findall(sql)} - _SKIP - _PROSE
    return reads, writes


def created_tables(sql: str) -> dict[str, dict]:
    out: dict[str, dict] = {}
    for name, body in _CREATE.findall(sql):
        cols: list[str] = []
        sensitive: list[str] = []
        for line in body.split(","):
            tok = line.strip().split()
            if not tok or tok[0].upper() in {"PRIMARY", "FOREIGN", "UNIQUE", "CONSTRAINT", "CHECK", "INDEX"}:
                continue
            col = tok[0].strip('"`')
            cols.append(col)
            if SENSITIVE.search(col):
                sensitive.append(col)
        out[_clean(name)] = {"columns": cols, "sensitive_columns": sensitive, "has_tenant_id": "tenant_id" in cols}
    return out


def mentions_tenant(sql: str) -> bool:
    return "tenant_id" in sql.lower()
