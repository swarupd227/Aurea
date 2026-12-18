"""Fingerprints of what a model call ran on (B-602).

A fingerprint is a SHA-256 of text: it says two things were the same or were not, and gives nothing back. The record of a
model call keeps fingerprints and counts, never the words of a prompt, a reply or a tool result.

Three are taken:

  prompt    the instructions as written (the system prompt before the day, the firm or the role are filled in where the
            caller names its template, else the system text as the caller gave it);
  tools     the tool catalogue offered on that call: each tool's name, description and input schema;
  request   everything that left the process on that call, after masking: system, messages and tools.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

SHORT = 12      # the characters shown to a person; the whole fingerprint is what is stored and compared


def of(text: str | bytes | None) -> str:
    raw = text if isinstance(text, bytes) else (text or "").replace("\r\n", "\n").encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def of_value(value: Any) -> str:
    return of(json.dumps(value, sort_keys=True, separators=(",", ":"), default=str))


def tools(catalogue: list[dict[str, Any]] | None) -> str | None:
    """The catalogue as offered to the model, whatever order it was built in. None when no tool was offered."""
    if not catalogue:
        return None
    return of_value(sorted(({"name": t.get("name"), "description": t.get("description"), "input_schema": t.get("input_schema")}
                            for t in catalogue), key=lambda t: str(t["name"])))


def request(system: str, messages: Any, catalogue: list[dict[str, Any]] | None = None) -> str:
    return of_value({"system": system, "messages": messages, "tools": tools(catalogue)})


def short(fingerprint: str | None) -> str | None:
    return fingerprint[:SHORT] if fingerprint else None
