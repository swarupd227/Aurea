"""A yes-or-no tool input is a boolean to the model and True or False to its executor (B-487).

    python -m tests.verify_tool_booleans
"""
from __future__ import annotations

import re
import sys

from app.core import tools as T

PASS, FAIL = [], []

# Their readers take only the words yes and no, as the document states them, so they stay text.
WORDS_ONLY = {"lrs_applies", "platform_earns"}


def check(label, got, want):
    ok = got == want
    (PASS if ok else FAIL).append(label)
    print(f"  {'PASS' if ok else 'FAIL'}  {label}: got {got!r}, want {want!r}")


def main() -> int:
    print("\n=== What the model is told ===")
    check("a boolean input is a JSON boolean", T._json_schema_type("boolean"), {"type": "boolean"})
    flags = [(k, i.name) for k, t in T.TOOLS.items() for i in t.inputs if i.type_name == "boolean"]
    check("there are yes-or-no inputs", len(flags) > 60, True)
    left = sorted({i.name for t in T.TOOLS.values() for i in t.inputs
                   if i.type_name == "string" and re.match(r"(yes|true)( or (no|false)| to | if |,|:)", i.description.strip(), re.I)} - WORDS_ONLY)
    check("no yes-or-no is still advertised as text, but the words-only two", left, [])

    print("\n=== What the executor reads ===")
    key, name = flags[0]
    for said, want in (("false", False), ("No", False), ("0", False), ("true", True), ("YES", True), (True, True), (False, False)):
        check(f"{said!r} reads {want}", T.coerce_inputs(key, {name: said})[name], want)
    check("empty is not given", name in T.coerce_inputs(key, {name: " "}), False)
    check("a word that is neither is left for the executor to refuse", T.coerce_inputs(key, {name: "maybe"})[name], "maybe")
    check("other inputs are untouched", T.coerce_inputs(key, {name: "no", "reason": "no"})["reason"], "no")
    check("an unknown tool is untouched", T.coerce_inputs("no_such_tool", {"x": "false"}), {"x": "false"})

    withdraw = next(k for k, t in T.TOOLS.items() for i in t.inputs if i.name == "withdraw" and "registration" in i.description)
    check("a registration withdrawn on 'no' is not withdrawn", T.coerce_inputs(withdraw, {"withdraw": "no"})["withdraw"], False)
    print(f"\n{len(PASS)} passed, {len(FAIL)} failed")
    return 1 if FAIL else 0


if __name__ == "__main__":
    sys.exit(main())
