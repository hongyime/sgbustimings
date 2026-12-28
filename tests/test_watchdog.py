import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))

from watchdog import HARD_LIMIT_MIN, RECOVER_AFTER_MIN, check_freshness  # noqa: E402


class FreshnessTests(unittest.TestCase):
    def setUp(self):
        self.dispatches = 0
        self.dispatch_result = (True, "")

    def dispatch(self):
        self.dispatches += 1
        return self.dispatch_result

    def test_normal_age_does_not_dispatch_or_fail(self):
        lines, fail = check_freshness(30, self.dispatch)
        self.assertEqual(self.dispatches, 0)
        self.assertEqual(fail, [])
        self.assertEqual(lines, ["- freshness OK"])

    def test_90_min_jitter_dispatches_without_failing(self):
        lines, fail = check_freshness(90, self.dispatch)
        self.assertEqual(self.dispatches, 1)
        self.assertEqual(fail, [])
        self.assertTrue(any("failsafe" in line for line in lines))

    def test_genuinely_stale_fails(self):
        lines, fail = check_freshness(HARD_LIMIT_MIN + 1, self.dispatch)
        self.assertTrue(fail)
        self.assertTrue(any("hard limit" in line for line in lines))

    def test_recovery_success_does_not_fail(self):
        lines, fail = check_freshness(800, self.dispatch)
        self.assertEqual(self.dispatches, 1)
        self.assertEqual(fail, [])

    def test_recovery_failure_fails(self):
        self.dispatch_result = (False, "gh: boom")
        lines, fail = check_freshness(90, self.dispatch)
        self.assertEqual(self.dispatches, 1)
        self.assertTrue(fail)
        self.assertTrue(any("boom" in line for line in lines))

    def test_exactly_hard_limit_is_not_stale(self):
        lines, fail = check_freshness(HARD_LIMIT_MIN, self.dispatch)
        self.assertEqual(fail, [])
        self.assertEqual(RECOVER_AFTER_MIN, 75)


if __name__ == "__main__":
    unittest.main()
