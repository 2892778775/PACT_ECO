"""Stable, process-independent identifiers."""

from __future__ import annotations

import hashlib
import json
from typing import Any


def canonical_json(value: Any) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str)


def stable_digest(*parts: Any, length: int = 64) -> str:
    payload = canonical_json(parts).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()[:length]


def stable_id(prefix: str, *parts: Any, length: int = 16) -> str:
    if not prefix or not prefix.replace("_", "").isalnum():
        raise ValueError("ID prefix must be non-empty and alphanumeric/underscore")
    return f"{prefix}_{stable_digest(*parts, length=length)}"
