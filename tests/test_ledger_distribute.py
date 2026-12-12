"""T-0514 largest-remainder distribute() ."""
import random
import unittest
from fractions import Fraction

from app.ledger import distribute


class DistributeTests(unittest.TestCase):
    def test_examples(self):
        self.assertEqual(distribute(100, [1, 1, 1]), [34, 33, 33])
        self.assertEqual(distribute(10, [1, 1, 1, 1]), [3, 3, 2, 2])
        # quotas 47.5, 32.5, 20: the two .5 remainders tie, the bigger weight wins
        self.assertEqual(distribute(100, [475, 325, 200]), [48, 32, 20])
        # remainder goes to the biggest fraction, not the biggest weight: 10*[0.66,0.34] = 6.6, 3.4
        self.assertEqual(distribute(10, [66, 34]), [7, 3])
        self.assertEqual(distribute(7, [5, 3, 2]), [4, 2, 1])  # 3.5, 2.1, 1.4 -> .5 wins
        self.assertEqual(distribute(5, [0, 1]), [0, 5])
        self.assertEqual(distribute(-100, [1, 1, 1]), [-34, -33, -33])
        self.assertEqual(distribute(0, [1, 2]), [0, 0])
        self.assertEqual(distribute(123, []), [123])
        self.assertEqual(distribute(123, [0, 0]), [123])

    def test_properties(self):
        rng = random.Random(514)
        for _ in range(3000):
            n = rng.randint(1, 9)
            weights = [rng.choice([0, 1, rng.randint(1, 10), rng.randint(1, 100000)]) for _ in range(n)]
            if sum(weights) == 0:
                weights[rng.randrange(n)] = rng.randint(1, 50)
            total = rng.choice([0, rng.randint(1, 100), rng.randint(-10**7, 10**7)])
            out = distribute(total, weights)
            s = sum(weights)
            self.assertEqual(len(out), n)
            self.assertEqual(sum(out), total)  # exact
            self.assertEqual(out, distribute(total, list(weights)))  # deterministic
            for w, x in zip(weights, out):
                quota = Fraction(total * w, s)
                self.assertLess(abs(x - quota), 1)  # each share is floor or ceil of its exact quota
                if w == 0:
                    self.assertEqual(x, 0)
            if total >= 0:  # Hamilton: every rounded-up share has a remainder >= every rounded-down one
                ups = [total * w % s for w, x in zip(weights, out) if x * s > total * w]
                downs = [total * w % s for w, x in zip(weights, out) if x * s <= total * w and total * w % s]
                if ups and downs:
                    self.assertGreaterEqual(min(ups), max(downs))

    def test_equal_split_is_order_stable(self):
        for total in range(0, 50):
            out = distribute(total, [1] * 3)
            self.assertEqual(out, sorted(out, reverse=True))
