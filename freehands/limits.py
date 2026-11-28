"""Inputs beyond ordinary use, recognised without a model (design 5.4).

`classes(*texts)` names the kinds of extreme input a text relies on: numbers with 25+ significant
digits, exponents of 300+, a literal repeated 1000+ times, control characters, Python runtime limits,
objects built to break code. Pure regular expressions and integer arithmetic.

For now this only counts: every defect a reviewer files is checked, and the kinds it hits go into
the event log, never to an agent and never into the defect's state. The "known limits" gate that
would act on it is deferred (design 5.4, appendix E). It comes back if, under the realistic reviewer
prompt, more than one defect in ten still hits the table, or a task is sent back twice or more for
such defects. Copied from spike/v02/limits.py, which also has the rule tests on the probes' defects.
"""

from __future__ import annotations

import math
import re

DIGITS = 25  # significant digits in one numeral
EXP = 300  # |decimal exponent|
REPEAT = 1000  # literal * N

RULES = {
    "digits": [re.compile(r"(?<![\w.])\d[\d_]{%d,}(?:\.\d+)?|\d*\.\d{%d,}" % (DIGITS - 1, DIGITS)),
               re.compile(r"(?<!\d)(\d{2,})\s*(?:位|-?digits?\b|significant)", re.I)],
    "exponent": [re.compile(r"\d[eE][+-]?(\d{3,})\b"), re.compile(r"(\d+)\)?\s*\*\*\s*(\d+)")],
    "repeat": [re.compile(r"(['\"])[^'\"]{1,20}\1\s*\*\s*(\d+)")],
    "control": [re.compile(r"\\x(?:0[0-8bcef]|1[0-9a-fA-F]|7[fF])|\\u00(?:0[0-8bcef]|1[0-9a-fA-F])"),
                re.compile(r"chr\(\s*(\d+)\s*\)")],
    "runtime": [re.compile(r"set_int_max_str_digits|int_max_str_digits|recursionlimit|getrecursionlimit", re.I)],
    "object": [re.compile(r"(?:子类|subclass)[^。.\n]{0,40}(?:重写|覆盖|overrid)|memoryview[^。.\n]{0,40}(?:releas|释放)"
                          r"|已释放[^。.\n]{0,10}(?:内存视图|memoryview)", re.I)],
}


def _hit(rule: str, m: re.Match) -> bool:
    g = m.groups()
    if rule == "digits" and g and g[0] is not None and m.re.pattern.startswith("(?<!\\d)("):
        return int(g[0]) >= DIGITS
    if rule == "exponent" and len(g) == 1:
        return int(g[0]) >= EXP
    if rule == "exponent" and len(g) == 2:
        base, exp = int(g[0]), int(g[1])
        return base > 1 and exp * math.log10(base) >= DIGITS - 1
    if rule == "repeat":
        return int(g[1]) >= REPEAT
    if rule == "control" and g and g[0] is not None and m.re.pattern.startswith("chr"):
        n = int(g[0])
        return n < 32 and n not in (9, 10, 13) or n == 127
    return True


def classes(*texts: str) -> list[str]:
    text = "\n".join(t for t in texts if t)
    return sorted({rule for rule, patterns in RULES.items() for p in patterns for m in p.finditer(text)
                   if _hit(rule, m)})
