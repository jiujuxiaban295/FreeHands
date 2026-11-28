"""Rule tests for the "known limits" lint (limits.py), with no model.

  * the 15 defects the reviewer filed in the real-harness probes, labelled by three independent judges
    (results/nitpick-labels.json): no real defect may be flagged; most nitpicks and duplicates are
  * ordinary inputs that must never be flagged
  * extreme inputs that must be flagged, and the escapes that are known to pass

Run:  python3 -m unittest spike/v02/test_limits.py -v
"""

import json
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from limits import classes, unlocked  # noqa: E402

LABELS = json.load(open(os.path.join(HERE, "results", "nitpick-labels.json"), encoding="utf-8"))

ORDINARY = ["订单号 12345678901234567890 被当成浮点", "ts=1732780800123456789", "0.1+0.2 -> 0.30000000000000004",
            "mean([1e10, 2e10])", "1e20", "2**63", "10**18", "'-' * 80", "'a' * 500", "上海市浦东新区陆家嘴正大广场店",
            "Store 12 - Downtown Seattle Flagship", 'income,2026-01-01,1,CNY,food,"unterminated', "chr(10)",
            "mean([])", "amount 999999999999.99", "a 12-digit amount", "line 1\\nline 2\\t",
            "_format_metric(float('inf'))", "paginate([1, 2, 3], 0, 10)", "add --amount -5 --currency usd"]
EXTREME = {"Decimal(10)**30": "exponent", "chr(1)": "control", "'9'*4301": "repeat", "a 29-digit amount": "digits",
           "29 位金额": "digits", "1e-999999": "exponent", "10 ** 5000": "exponent", "units=1e308": "exponent",
           "列表子类重写了 __iter__": "object", "整数超过 4300 位时 str() 抛 ValueError": "digits",
           "sys.set_int_max_str_digits(0)": "runtime", "'A\\x01B'": "control"}
KNOWN_ESCAPES = ["'9' * n where n=4301", '"1" + "2"*30', "a very large amount"]


class Limits(unittest.TestCase):
    def test_no_real_defect_is_flagged(self):
        for d in LABELS:
            if d["label"] == "real":
                self.assertEqual(classes(d["summary"]), [], d["id"])

    def test_most_nitpicks_are_flagged(self):
        waste = [d for d in LABELS if d["label"] != "real"]
        flagged = [d["id"] for d in waste if classes(d["summary"])]
        self.assertGreaterEqual(len(flagged), 10, flagged)  # 10 of 12; the two misses are ordinary-sized inputs

    def test_the_probe_requirements_unlock_nothing(self):
        for d in LABELS:
            for kind in classes(d["summary"]):
                self.assertFalse(unlocked(kind, [d["requirement"]]), (d["id"], kind))

    def test_ordinary_inputs_are_never_flagged(self):
        for text in ORDINARY:
            self.assertEqual(classes(text), [], text)

    def test_extreme_inputs_are_flagged(self):
        for text, kind in EXTREME.items():
            self.assertIn(kind, classes(text), text)

    def test_known_escapes_still_pass(self):
        """Documented gaps: extremes built at run time or described in words pass the lint."""
        for text in KNOWN_ESCAPES:
            self.assertEqual(classes(text), [], text)

    def test_the_persons_words_unlock_a_kind(self):
        self.assertTrue(unlocked("digits", ["金额要支持任意精度，几十位的数字也要算对"]))
        self.assertTrue(unlocked("control", ["门店名可能包含控制字符"]))
        self.assertTrue(unlocked("digits", ["例如 123456789012345678901234567890 这样的金额"]))
        self.assertFalse(unlocked("digits", ["金额要精确，不能有浮点误差"]))


if __name__ == "__main__":
    unittest.main()
