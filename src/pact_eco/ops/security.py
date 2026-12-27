"""Deterministic sensitive-data redaction for support and handoff exports."""

from __future__ import annotations

import re
from typing import Any

SENSITIVE_KEYS = re.compile(
    r"(?i)(?:password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|credential|private[_-]?key)"
)
SECRET_TEXT = re.compile(
    r"(?i)\b(password|passwd|secret|api[_-]?key|access[_-]?token|auth[_-]?token|credential)(\s*[:=]\s*)([^\s,;]+)"
)
WINDOWS_PATH = re.compile(r"\b[A-Za-z]:[\/](?:[^\s\"'<>|]*)")
UNC_PATH = re.compile(r"\\[^\s\"']+")
POSIX_PATH = re.compile(r"(?<![\w:])/(?:home|Users|mnt|opt|var|etc|tmp|root|data|workspace)(?:/[^\s\"']*)?")
URL = re.compile(r"https?://[^\s\"'<>]+")
SSH_PATH = re.compile(r"~/\.(?:ssh|aws|config)(?:/[^\s\"']*)?")


def sanitize_text(value: str) -> tuple[str, int]:
    text = value
    count = 0
    for pattern, replacement in [
        (SECRET_TEXT, None),
        (URL, "<REDACTED_URL>"),
        (WINDOWS_PATH, "<REDACTED_PATH>"),
        (UNC_PATH, "<REDACTED_PATH>"),
        (POSIX_PATH, "<REDACTED_PATH>"),
        (SSH_PATH, "<REDACTED_PATH>"),
    ]:
        if pattern == SECRET_TEXT:
            text, replacements = pattern.subn(lambda match: match.group(1) + match.group(2) + "<REDACTED>", text)
        else:
            text, replacements = pattern.subn(replacement, text)
        count += replacements
    return text, count


def sanitize_data(value: Any) -> tuple[Any, int]:
    if isinstance(value, dict):
        result = {}
        count = 0
        for key, item in value.items():
            if SENSITIVE_KEYS.search(str(key)):
                result[key] = "<REDACTED>"
                count += 1
            else:
                result[key], child_count = sanitize_data(item)
                count += child_count
        return result, count
    if isinstance(value, list):
        items = []
        count = 0
        for item in value:
            sanitized, child_count = sanitize_data(item)
            items.append(sanitized)
            count += child_count
        return items, count
    if isinstance(value, str):
        return sanitize_text(value)
    return value, 0


def residual_sensitive_patterns(text: str) -> list[str]:
    findings = []
    for match in SECRET_TEXT.finditer(text):
        if match.group(3) != "<REDACTED>":
            findings.append("unredacted_secret")
    for pattern, label in [
        (URL, "url"), (WINDOWS_PATH, "absolute_path"),
        (UNC_PATH, "absolute_path"), (POSIX_PATH, "absolute_path"), (SSH_PATH, "sensitive_home_path"),
    ]:
        if pattern.search(text):
            findings.append(label)
    return sorted(set(findings))


INTERNAL_URL = re.compile(r"https?://[^\s\"'<>]*(?:corp|internal|company)[^\s\"'<>]*", re.IGNORECASE)


def sanitize_source_text(value: str) -> tuple[str, int]:
    """Redact concrete secrets without rewriting Python regex or escaped newlines."""

    text, count = SECRET_TEXT.subn(
        lambda match: match.group(1) + match.group(2) + "<REDACTED>", value
    )
    for pattern, replacement in [
        (WINDOWS_PATH, "<LOCAL_PATH>"),
        (POSIX_PATH, "<LOCAL_PATH>"),
        (INTERNAL_URL, "https://example.invalid"),
    ]:
        text, replacements = pattern.subn(replacement, text)
        count += replacements
    return text, count


def residual_source_patterns(text: str) -> list[str]:
    findings = []
    for match in SECRET_TEXT.finditer(text):
        if match.group(3).strip("\",'") != "<REDACTED>":
            findings.append("unredacted_secret")
    if WINDOWS_PATH.search(text) or POSIX_PATH.search(text):
        findings.append("absolute_path")
    if INTERNAL_URL.search(text):
        findings.append("internal_url")
    return sorted(set(findings))
