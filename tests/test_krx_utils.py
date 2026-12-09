"""KRX helpers (trader-budget/krx_utils.py): tick sizes, round-trip costs and
the day-trading market phase. Offline, every number checked by hand."""

import datetime
import unittest

from _load import load

krx = load("trader-budget", "krx_utils")

D = datetime.datetime


class TickSize(unittest.TestCase):
    def test_every_band_edge(self):
        cases = [(1, 1), (1999, 1), (2000, 5), (4999, 5), (5000, 10), (19999, 10), (20000, 50),
                 (49999, 50), (49950, 50), (50000, 100), (199999, 100), (200000, 500), (499999, 500),
                 (500000, 1000), (1234000, 1000)]
        for price, tick in cases:
            self.assertEqual(krx.get_krx_tick_size(price), tick, price)

    def test_bad_prices(self):
        for bad in (0, -1, "abc", None, float("nan"), True):
            with self.assertRaises(ValueError):
                krx.get_krx_tick_size(bad)

    def test_buy_rounds_up_across_band_edges(self):
        self.assertEqual(krx.snap_to_krx_tick(1999.3, "buy"), 2000)      # tick 1 -> ceil 2,000
        self.assertEqual(krx.snap_to_krx_tick(1999, "buy"), 1999)        # already on the grid
        self.assertEqual(krx.snap_to_krx_tick(49951, "buy"), 50000)      # tick 50 -> 50,000 (a 100 tick price)
        self.assertEqual(krx.snap_to_krx_tick(49950, "buy"), 49950)
        self.assertEqual(krx.snap_to_krx_tick(4996, "buy"), 5000)
        self.assertEqual(krx.snap_to_krx_tick(199901, "buy"), 200000)
        self.assertEqual(krx.snap_to_krx_tick(499501, "buy"), 500000)
        self.assertEqual(krx.snap_to_krx_tick(71030, "buy"), 71100)
        self.assertEqual(krx.snap_to_krx_tick("71,000", "buy"), 71000)

    def test_stop_and_target_round_down(self):
        self.assertEqual(krx.snap_to_krx_tick(2003, "stop"), 2000)
        self.assertEqual(krx.snap_to_krx_tick(50070, "stop"), 50000)
        self.assertEqual(krx.snap_to_krx_tick(49999, "stop"), 49950)
        self.assertEqual(krx.snap_to_krx_tick(69349.5, "stop"), 69300)
        self.assertEqual(krx.snap_to_krx_tick(72099, "target"), 72000)
        self.assertEqual(krx.snap_to_krx_tick(500999, "target"), 500000)
        self.assertEqual(krx.snap_to_krx_tick(1.7, "STOP"), 1)
        # float noise from a feed never pushes a price over a tick
        self.assertEqual(krx.snap_to_krx_tick(70000.00000001, "target"), 70000)
        self.assertEqual(krx.snap_to_krx_tick(69999.99999999, "buy"), 70000)

    def test_bad_sides_and_snaps(self):
        with self.assertRaises(ValueError):
            krx.snap_to_krx_tick(70000, "sell")
        with self.assertRaises(ValueError):
            krx.snap_to_krx_tick(0.4, "stop")                # floors to 0 won

    def test_is_on_tick(self):
        self.assertTrue(krx.is_on_tick(49950))
        self.assertTrue(krx.is_on_tick(50000))
        self.assertFalse(krx.is_on_tick(50050))
        self.assertFalse(krx.is_on_tick(1999.5))
        self.assertFalse(krx.is_on_tick(0))


class Costs(unittest.TestCase):
    def test_round_trip_by_hand(self):
        r = krx.calc_krx_round_trip_cost(70000, 71400, 10)
        # buy 700,000: fee floor(105.0) = 105. sell 714,000: fee floor(107.1) = 107,
        # tax 0.20 % = 1,428. costs 1,640, gross 14,000, net 12,360.
        self.assertEqual((r["buy_amount"], r["sell_amount"]), (700000, 714000))
        self.assertEqual((r["buy_fee"], r["sell_fee"], r["sell_tax"]), (105, 107, 1428))
        self.assertEqual((r["total_cost"], r["gross_pnl"], r["net_pnl"]), (1640, 14000, 12360))
        self.assertIsNone(r["net_r_multiple"])

    def test_net_r_multiple_with_a_stop(self):
        r = krx.calc_krx_round_trip_cost(70000, 71400, 10, stop_price=69300)
        # at the stop: sell 693,000, fee floor(103.95) = 103, tax 1,386, + buy fee 105 = 1,594
        # loss 7,000 + 1,594 = 8,594. 2R gross is 12,360 / 8,594 = 1.4382R net.
        self.assertEqual(r["stop_cost"], 1594)
        self.assertEqual(r["risk_krw"], 8594)
        self.assertEqual(r["gross_r_multiple"], 2.0)
        self.assertEqual(r["net_r_multiple"], 1.4382)

    def test_truncation_never_rounds_up(self):
        r = krx.calc_krx_round_trip_cost(1999, 2005, 3)
        # buy 5,997: fee 0.89955 -> 0. sell 6,015: fee 0.90225 -> 0, tax 12.03 -> 12
        self.assertEqual((r["buy_fee"], r["sell_fee"], r["sell_tax"], r["net_pnl"]), (0, 0, 12, 6))

    def test_markets_and_overrides(self):
        k = krx.calc_krx_round_trip_cost(10000, 10000, 100, "KOSDAQ")
        self.assertEqual(k["sell_tax"], 2000)                # 0.20 % of 1,000,000
        x = krx.calc_krx_round_trip_cost(10000, 10000, 100, "KONEX")
        self.assertEqual(x["sell_tax"], 1000)                # 0.10 %
        o = krx.calc_krx_round_trip_cost(10000, 10000, 100, "kospi", fee_rate=0.0, tax_rates={"KOSPI": 0.0015})
        self.assertEqual((o["sell_tax"], o["buy_fee"], o["net_pnl"]), (1500, 0, -1500))

    def test_refusals(self):
        for args in ((70000, 71000, 0), (70000, 71000, 1.5), (0, 71000, 1), (70000, 71000, 1, "NYSE"),
                     (70000, 71000, 1, "KOSPI", 1.0)):
            with self.assertRaises(ValueError):
                krx.calc_krx_round_trip_cost(*args)
        with self.assertRaises(ValueError):
            krx.calc_krx_round_trip_cost(70000, 71000, 1, stop_price=70000)

    def test_max_qty_for_loss_counts_the_costs(self):
        # gross: 50,000 / 700 = 71 shares. With costs, 58 x 700 = 40,600 + 9,249 = 49,849; 59 is over.
        self.assertEqual(krx.max_qty_for_loss(70000, 69300, 50000), 58)
        r = krx.calc_krx_round_trip_cost(70000, 69300, 58)
        self.assertEqual(-r["net_pnl"], 49849)
        self.assertGreater(-krx.calc_krx_round_trip_cost(70000, 69300, 59)["net_pnl"], 50000)
        self.assertEqual(krx.max_qty_for_loss(500000, 400000, 50000), 0)
        self.assertEqual(krx.buy_cash_needed(70000, 58), 4060000 + 609)


class MarketPhase(unittest.TestCase):
    def phase(self, *args, **kw):
        return krx.check_krx_market_phase(D(*args), **kw)

    def test_a_normal_day(self):
        cases = [((8, 59, 59), "PRE_MARKET"), ((9, 0), "OPEN_NOISE"), ((9, 4, 59), "OPEN_NOISE"),
                 ((9, 5), "ACTIVE_ENTRY"), ((14, 49, 59), "ACTIVE_ENTRY"), ((14, 50), "LATE_NO_ENTRY"),
                 ((15, 14, 59), "LATE_NO_ENTRY"), ((15, 15), "FORCE_FLATTEN"), ((15, 29, 59), "FORCE_FLATTEN"),
                 ((15, 30), "CLOSED"), ((23, 0), "CLOSED"), ((0, 0), "PRE_MARKET")]
        for hms, want in cases:
            r = self.phase(2026, 12, 9, *hms)                    # a Wednesday
            self.assertEqual(r["phase"], want, hms)
            self.assertEqual(r["new_entries_allowed"], want == "ACTIVE_ENTRY", hms)
            self.assertEqual(r["flatten"], want == "FORCE_FLATTEN", hms)
        self.assertEqual(self.phase(2026, 12, 9, 10, 0)["session"], "09:00-15:30")

    def test_weekends_and_holidays(self):
        r = self.phase(2026, 12, 12, 10, 0)                      # Saturday
        self.assertEqual((r["phase"], r["reason"], r["trading_day"]), ("CLOSED", "weekend", False))
        for day in ((2026, 2, 17), (2026, 6, 3), (2026, 7, 17), (2026, 9, 25), (2026, 10, 5), (2026, 12, 31)):
            r = self.phase(*(day + (10, 0)))
            self.assertEqual(r["phase"], "CLOSED", day)
            self.assertIn("KRX holiday", r["reason"])
        r = self.phase(2026, 12, 10, 10, 0, extra_holidays=["2026-12-10"])
        self.assertEqual(r["phase"], "CLOSED")

    def test_krx_holidays_from_the_config(self):
        forms = (["2027-01-01"], [{"date": "2027-01-01", "name": "New Year's Day"}], {"2027-01-01": "New Year's Day"})
        for extra in forms:
            self.assertIn("2027-01-01", krx.normalize_holidays(extra), extra)
            r = self.phase(2027, 1, 1, 10, 0, extra_holidays=extra)
            self.assertEqual((r["phase"], r["trading_day"]), ("CLOSED", False), extra)
        self.assertIn("New Year's Day (krx_holidays)", self.phase(2027, 1, 1, 10, 0, extra_holidays=forms[2])["reason"])
        self.assertEqual(krx.normalize_holidays(None), {})
        for bad in (["2027-13-01"], [{"name": "no date"}], "2027-01-01", 5):
            with self.assertRaises(ValueError):
                krx.normalize_holidays(bad)
        self.assertTrue(krx.calendar_covers(2026))
        self.assertFalse(krx.calendar_covers(2027))
        self.assertTrue(krx.calendar_covers(2027, ["2027-01-01"]))
        # the year's first trading day follows your list: 2027-01-04 opens at 10:00
        self.assertEqual(krx.krx_session(datetime.date(2027, 1, 4), ["2027-01-01"])[0], datetime.time(10, 0))

    def test_late_open_days_move_every_boundary(self):
        self.assertEqual(self.phase(2026, 1, 2, 9, 30)["phase"], "PRE_MARKET")     # opens 10:00
        self.assertEqual(self.phase(2026, 1, 2, 10, 3)["phase"], "OPEN_NOISE")
        self.assertEqual(self.phase(2026, 1, 2, 14, 50)["phase"], "LATE_NO_ENTRY")  # the close is still 15:30
        r = self.phase(2026, 11, 19, 15, 30)                     # exam day: 10:00 to 16:30
        self.assertEqual((r["phase"], r["session"]), ("ACTIVE_ENTRY", "10:00-16:30"))
        self.assertEqual(self.phase(2026, 11, 19, 16, 15)["phase"], "FORCE_FLATTEN")

    def test_aware_times_are_converted_to_kst(self):
        utc = datetime.timezone.utc
        self.assertEqual(krx.check_krx_market_phase(D(2026, 12, 9, 1, 0, tzinfo=utc))["phase"], "ACTIVE_ENTRY")
        self.assertEqual(krx.check_krx_market_phase(D(2026, 12, 9, 6, 20, tzinfo=utc))["phase"], "FORCE_FLATTEN")
        self.assertEqual(krx.check_krx_market_phase(D(2026, 12, 9, 10, 0, tzinfo=krx.KST))["phase"], "ACTIVE_ENTRY")

    def test_kst_clock_helpers(self):
        self.assertEqual(krx.parse_now_kst("2026-12-09 10:15"), D(2026, 12, 9, 1, 15))
        self.assertEqual(krx.parse_now_kst("2026-12-09T01:15:00Z"), D(2026, 12, 9, 1, 15))
        self.assertEqual(krx.to_kst(D(2026, 12, 9, 1, 15)), D(2026, 12, 9, 10, 15))


class Symbols(unittest.TestCase):
    def test_codes_and_money(self):
        for ok in ("005930", "035720", "0126Z0"):
            self.assertTrue(krx.is_krx_code(ok), ok)
        for bad in ("TSLA", "5930", "0059300", "A05930", "00593A"):
            self.assertFalse(krx.is_krx_code(bad), bad)
        self.assertEqual(krx.won(1234567), "1,234,567 won")
        self.assertEqual(krx.yahoo_symbol("005930"), "005930.KS")
        self.assertEqual(krx.yahoo_symbol("035720", "KOSDAQ"), "035720.KQ")


if __name__ == "__main__":
    unittest.main()
