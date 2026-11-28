"""Inputs beyond ordinary use, recognised without a model (prototype of the "known limits" gate).

`classes(*texts)` names the kinds of extreme input a defect's trigger or description relies on:
numbers with 25+ significant digits, exponents of 300+, a literal repeated 1000+ times, control
characters, Python runtime limits, objects built to break code. `unlocked(kind, words)` is true when
the person's own words ask for that kind (a keyword, or such an input themselves); the planner's
checks never unlock anything. Pure regular expressions and integer arithmetic.
"""
import math, re
DIGITS = 25          # significant digits in one numeral
EXP = 300            # |decimal exponent|
REPEAT = 1000        # literal * N
RULES = {
  "digits":   [re.compile(r"(?<![\w.])\d[\d_]{%d,}(?:\.\d+)?|\d*\.\d{%d,}" % (DIGITS-1, DIGITS)),
               re.compile(r"(?<!\d)(\d{2,})\s*(?:位|-?digits?\b|significant)", re.I)],
  "exponent": [re.compile(r"\d[eE][+-]?(\d{3,})\b"), re.compile(r"(\d+)\)?\s*\*\*\s*(\d+)")],
  "repeat":   [re.compile(r"(['\"])[^'\"]{1,20}\1\s*\*\s*(\d+)")],
  "control":  [re.compile(r"\\x(?:0[0-8bcef]|1[0-9a-fA-F]|7[fF])|\\u00(?:0[0-8bcef]|1[0-9a-fA-F])"),
               re.compile(r"chr\(\s*(\d+)\s*\)")],
  "runtime":  [re.compile(r"set_int_max_str_digits|int_max_str_digits|recursionlimit|getrecursionlimit", re.I)],
  "object":   [re.compile(r"(?:子类|subclass)[^。.\n]{0,40}(?:重写|覆盖|overrid)|memoryview[^。.\n]{0,40}(?:releas|释放)|已释放[^。.\n]{0,10}(?:内存视图|memoryview)", re.I)],
}
UNLOCK = {
  "digits":   ["任意精度", "高精度", "大整数", "大数", "arbitrary precision", "bignum", "big integer"],
  "exponent": ["任意精度", "高精度", "科学计数", "arbitrary precision", "bignum", "overflow", "溢出"],
  "repeat":   ["大文件", "海量", "百万行", "性能", "large file", "performance"],
  "control":  ["控制字符", "二进制", "任意字节", "binary", "control char"],
  "runtime":  ["递归", "recursion", "int_max_str_digits"],
  "object":   ["子类", "subclass", "memoryview"],
}
def _hit(rule, m):
    g = m.groups()
    if rule == "digits" and g and g[0] is not None and m.re.pattern.startswith("(?<!\\d)("):
        return int(g[0]) >= DIGITS
    if rule == "exponent" and len(g) == 1:
        return int(g[0]) >= EXP
    if rule == "exponent" and len(g) == 2:
        b, e = int(g[0]), int(g[1])
        return b > 1 and e * math.log10(b) >= DIGITS - 1
    if rule == "repeat":
        return int(g[1]) >= REPEAT
    if rule == "control" and g and g[0] is not None and m.re.pattern.startswith("chr"):
        n = int(g[0]); return n < 32 and n not in (9, 10, 13) or n == 127
    return True
def classes(*texts):
    text = "\n".join(t for t in texts if t)
    return sorted({r for r, ps in RULES.items() for p in ps for m in p.finditer(text) if _hit(r, m)})
def unlocked(rule, human_words):
    w = "\n".join(human_words).lower()
    return any(k.lower() in w for k in UNLOCK[rule]) or rule in classes(*human_words)
