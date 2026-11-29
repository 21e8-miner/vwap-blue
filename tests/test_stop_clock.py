"""stop_clock_check.py: the slot profile, the clock ATR and its fallback to the engine's ATR."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import stop_clock_check as sc  # noqa: E402


def day(d, rng, price=100.0, start=570, end=960):
    """One session of 5-minute bars, flat price, high − low = price × rng(minute)."""
    out = []
    for m in range(start, end, 5):
        r = rng(m) * price
        out.append({"ts": hash((d, m)), "d": d, "mins": m, "o": price, "h": price + r / 2, "l": price - r / 2, "c": price,
                    "v": 1000, "hlReal": True})
    return out


U = lambda m: 0.004 if m < 600 else 0.001      # a loud first half hour, then quiet
FLAT = lambda m: 0.002


class TestSlotProfile(unittest.TestCase):

    def test_needs_three_prior_sessions_and_ignores_the_focus_day(self):
        bars = day("2026-01-02", U) + day("2026-01-05", U)
        self.assertIsNone(sc.slot_profile(bars + day("2026-01-06", FLAT), "2026-01-06"))
        bars += day("2026-01-06", U)
        prof = sc.slot_profile(bars + day("2026-01-07", lambda m: 0.05), "2026-01-07")
        self.assertAlmostEqual(prof[600 // 5], 0.001, places=6, msg="quiet slots read the prior days, not the loud focus day")
        self.assertAlmostEqual(prof[570 // 5], 0.004, places=6)

    def test_a_days_first_bar_takes_its_own_range_not_the_overnight_gap(self):
        a = day("2026-01-02", FLAT, price=100.0)
        b = day("2026-01-05", FLAT, price=110.0)          # a 10% gap overnight
        c = day("2026-01-06", FLAT, price=100.0)
        prof = sc.slot_profile(a + b + c + day("2026-01-07", FLAT), "2026-01-07")
        self.assertLess(prof[570 // 5], 0.01)


class TestClockAtr(unittest.TestCase):

    def test_flat_volatility_gives_the_engines_atr(self):
        bars = sum((day(d, FLAT) for d in ("2026-01-02", "2026-01-05", "2026-01-06", "2026-01-07")), [])
        prof = sc.slot_profile(bars, "2026-01-07")
        end = len(bars) - 30
        self.assertAlmostEqual(sc.clock_atr(bars, end, prof), sc._BASE_TRAIL(bars, end, end)[0], places=6)

    def test_the_clock_is_wide_at_the_open_and_tight_after_it(self):
        bars = sum((day(d, U) for d in ("2026-01-02", "2026-01-05", "2026-01-06", "2026-01-07")), [])
        prof = sc.slot_profile(bars, "2026-01-07")
        i0 = next(i for i, b in enumerate(bars) if b["d"] == "2026-01-07")
        at_open = i0 + 1                                   # 09:35: the window is mostly yesterday's quiet afternoon
        later = i0 + 18                                    # 11:00: the window still carries the open's ranges
        base = lambda e: sc._BASE_TRAIL(bars, e, e)[0]
        self.assertGreater(sc.clock_atr(bars, at_open, prof), base(at_open))
        self.assertLess(sc.clock_atr(bars, later, prof), base(later))

    def test_a_loud_day_scales_the_profile_up(self):
        prior = sum((day(d, FLAT) for d in ("2026-01-02", "2026-01-05", "2026-01-06")), [])
        quiet = prior + day("2026-01-07", FLAT)
        loud = prior + day("2026-01-07", lambda m: 0.006)
        prof = sc.slot_profile(quiet, "2026-01-07")
        end = len(quiet) - 30
        self.assertAlmostEqual(sc.clock_atr(loud, end, prof) / sc.clock_atr(quiet, end, prof), 3.0, places=2)

    def test_the_trail_falls_back_to_the_engine_without_a_profile(self):
        bars = day("2026-01-02", U) + day("2026-01-05", U)
        sc._profiles.clear()
        self.assertEqual(sc.clock_trail(bars, 40, 60), sc._BASE_TRAIL(bars, 40, 60))


if __name__ == "__main__":
    unittest.main()
