import unittest
from main import DayState, Position, Quote, order_tag, pick_credit_spread

GOOD = [
    Quote("SPY", "put", 560, 600, 1.90, 2.00, -0.20, 0.18, 10, 5000),
    Quote("SPY", "put", 555, 600, 0.98, 1.02, -0.11, 0.19, 10, 4000),
]

class TestBot(unittest.TestCase):
    def test_picks_defined_risk_spread_within_cap(self):
        p = pick_credit_spread(GOOD, equity=100_000)
        self.assertIsNotNone(p)
        self.assertLessEqual(p.max_loss, 0.005 * 100_000)
        self.assertGreater(p.credit, 0)

    def test_illiquid_or_wide_spread_means_cash(self):
        bad = [Quote("SPY", "put", 560, 600, 0.10, 2.00, -0.20, 0.18, 10, 10),
               Quote("SPY", "put", 555, 600, 0.05, 1.00, -0.11, 0.19, 10, 10)]
        self.assertIsNone(pick_credit_spread(bad, equity=100_000))

    def test_non_option_rejected(self):
        bad = [Quote("SPY", "stock", 560, 600, 1.9, 2.0, -0.2, 0.18, 10, 5000),
               Quote("SPY", "stock", 550, 600, 0.95, 1.05, -0.11, 0.19, 10, 4000)]
        self.assertIsNone(pick_credit_spread(bad, equity=100_000))

    def test_daily_loss_stop(self):
        s = DayState(equity_start=100_000, pnl_today=-1_500)
        self.assertFalse(s.may_trade())

    def test_exit_rules(self):
        p = Position("SPY", "put", 560, 550, credit=0.85, contracts=1)
        self.assertEqual(p.exit_signal(0.40), "take_profit_50pct")
        self.assertEqual(p.exit_signal(1.80), "stop_loss_2x_credit")
        self.assertIsNone(p.exit_signal(0.85))

    def test_order_tag(self):
        self.assertEqual(order_tag("ABCDEF12", 3), "mf1.abcdef12.3")
        with self.assertRaises(ValueError):
            order_tag("short", 1)

if __name__ == "__main__":
    unittest.main()
