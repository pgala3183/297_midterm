import unittest
from datetime import datetime

from harness.cron import Cron, CronError


def local(*args) -> datetime:
    return datetime(*args).astimezone()  # naive -> aware local


class CronTests(unittest.TestCase):
    def nxt(self, expr, *start):
        return Cron.parse(expr).next_after(local(*start)).astimezone().replace(tzinfo=None)

    def test_every_minute(self):
        self.assertEqual(self.nxt("* * * * *", 2026, 12, 10, 14, 3, 30), datetime(2026, 12, 10, 14, 4))

    def test_steps_and_ranges(self):
        self.assertEqual(self.nxt("*/15 * * * *", 2026, 12, 10, 14, 3), datetime(2026, 12, 10, 14, 15))
        self.assertEqual(self.nxt("0 9-17/4 * * *", 2026, 12, 10, 14, 0), datetime(2026, 12, 10, 17, 0))

    def test_weekdays_skip_weekend(self):
        # 2026-12-11 is a Friday; the next weekday 09:00 after Friday 10:00 is Monday the 14th.
        self.assertEqual(self.nxt("0 9 * * 1-5", 2026, 12, 11, 10, 0), datetime(2026, 12, 14, 9, 0))
        self.assertEqual(self.nxt("0 9 * * mon-fri", 2026, 12, 11, 10, 0), datetime(2026, 12, 14, 9, 0))

    def test_sunday_is_0_or_7(self):
        self.assertEqual(Cron.parse("0 0 * * 7").weekdays, frozenset({0}))

    def test_month_rollover_and_names(self):
        self.assertEqual(self.nxt("30 8 1 jan *", 2026, 12, 10, 0, 0), datetime(2027, 1, 1, 8, 30))

    def test_dom_or_dow_when_both_restricted(self):
        # Classic cron: day 15 OR any Monday. After Thu 2026-12-10 the first match is Mon the 14th.
        self.assertEqual(self.nxt("0 12 15 * 1", 2026, 12, 10, 13, 0), datetime(2026, 12, 14, 12, 0))

    def test_macros(self):
        self.assertEqual(self.nxt("@hourly", 2026, 12, 10, 14, 3), datetime(2026, 12, 10, 15, 0))
        self.assertEqual(self.nxt("@daily", 2026, 12, 10, 14, 3), datetime(2026, 12, 11, 0, 0))

    def test_strictly_after(self):
        self.assertEqual(self.nxt("0 9 * * *", 2026, 12, 10, 9, 0), datetime(2026, 12, 11, 9, 0))

    def test_bad_expressions(self):
        for bad in ["* * * *", "60 * * * *", "* 24 * * *", "*/0 * * * *", "a b c d e", "0 0 30 2 *"]:
            with self.subTest(bad=bad), self.assertRaises(CronError):
                Cron.parse(bad).next_after(local(2026, 1, 1))


if __name__ == "__main__":
    unittest.main()
