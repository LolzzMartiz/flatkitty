"""T-0549: the golden extraction eval runs in the normal test suite and fails on any regression vs its baseline."""
import json
import unittest

from tests.golden import run


class GoldenEval(unittest.TestCase):
    def test_enough_cases(self):
        cases = run.load_cases()
        self.assertGreaterEqual(sum(1 for c in cases if c["type"] == "email"), 60)
        tags = {t for c in cases for t in c.get("tags", [])}
        for need in ("bank_debit", "credit", "upi_p2p", "upi_merchant", "reversal", "failed", "refund", "card_bill",
                     "self_transfer", "food", "utility", "multi_currency", "date"):
            self.assertIn(need, tags)

    def test_no_regression(self):
        from app import config
        saved = config.DB_PATH
        try:
            r = run.evaluate()
        finally:
            config.DB_PATH = saved
        base = json.loads(run.BASELINE.read_text())
        self.assertEqual(run.regressions(r, base), [])
