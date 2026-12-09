"""trader-entry for KRX (krx_entry.py): the opening-range and level triggers on
the Seoul session, the 09:00-09:05 open noise, the 14:50 entry cutoff, the
15:20 closing auction, late-open days, the tick snap shared with trader-budget
and the entry.json contract trader-exit reads. Offline: the bars come from
tests/krx_entry_fixtures.py, and opening a connection fails the test."""

import io
import json
import os
import shutil
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from _load import load
import krx_entry_fixtures as fx

ke = load("trader-entry", "krx_entry")
exitp = load("trader-exit", "exit")
krx = load("trader-budget", "krx_utils")


def no_network(*a, **kw):
    raise AssertionError("the offline tests must not open a connection")


def chart(doc=None):
    ch = ke.us.parse_chart(json.dumps(doc or fx.chart()), fx.YSYM)
    ch["code"], ch["exchange"] = fx.CODE, "KOSPI"
    return ch


def at(text, doc=None, **kw):
    """evaluate() at a Seoul time like "2026-12-09 09:35"."""
    return ke.evaluate(chart(doc), krx.parse_now_kst(text), **kw)


def run(mod, argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = mod.main(argv)
    return code, out.getvalue(), err.getvalue()


class NoNetwork(unittest.TestCase):
    def setUp(self):
        p = mock.patch("urllib.request.urlopen", no_network)
        p.start()
        self.addCleanup(p.stop)


# ---------------------------------------------------------------- the clock

class Window(unittest.TestCase):
    def window(self, day, cfg=None):
        s = krx.krx_session(day)
        a, b = ke.entry_window(day, s, dict(ke.DEFAULTS, **(cfg or {})))
        return a.strftime("%H:%M"), b.strftime("%H:%M")

    def test_normal_day_is_0905_to_1450(self):
        self.assertEqual(self.window(fx.DAY), ("09:05", "14:50"))

    def test_exam_day_moves_both_ends_an_hour(self):
        self.assertEqual(self.window(fx.LATE_DAY), ("10:05", "15:50"))

    def test_first_trading_day_moves_only_the_open(self):
        import datetime
        self.assertEqual(self.window(datetime.date(2026, 1, 2)), ("10:05", "14:50"))

    def test_config_can_narrow_but_never_widen(self):
        self.assertEqual(self.window(fx.DAY, {"no_entries_before": "09:30", "no_entries_after": "14:00"}),
                         ("09:30", "14:00"))
        self.assertEqual(self.window(fx.DAY, {"no_entries_before": "09:00", "no_entries_after": "15:10"}),
                         ("09:05", "14:50"))

    def test_bad_config_time_is_worded_in_seoul_time(self):
        with self.assertRaises(ke.EntryError) as cm:
            ke.parse_hhmm("25:00", "no_entries_after")
        self.assertIn("Seoul", str(cm.exception))


# ---------------------------------------------------------------- the rule

class OpeningRange(unittest.TestCase):
    def test_range_and_first_close_above(self):
        r = at("2026-12-09 09:35")
        self.assertEqual(r["opening_range"]["high"], 71500)
        self.assertEqual(r["opening_range"]["low"], 69800)
        self.assertEqual(r["opening_range"]["bars"], 3)
        self.assertEqual(r["status"], "triggered")
        t = r["trigger"]
        self.assertEqual((t["bar_start"], t["time"], t["bar_index"], t["price"]), ("09:30", "09:35", 6, 71600))
        self.assertTrue(r["actionable"])
        self.assertEqual(r["market_phase"], "ACTIVE_ENTRY")

    def test_wick_above_is_not_a_trigger_and_equal_is_not_above(self):
        r = at("2026-12-09 09:30")
        self.assertEqual(r["status"], "waiting")
        self.assertEqual(r["last"]["close"], 71400)        # the 09:25 bar's high was 71,800
        r = at("2026-12-09 10:00", setup="level", level=71400)
        self.assertEqual(r["trigger"]["bar_start"], "09:30")   # 09:25 closed AT 71,400, not above

    def test_forming_bar_does_not_count(self):
        r = at("2026-12-09 09:33")
        self.assertEqual(r["status"], "waiting")
        self.assertEqual(r["forming"]["bar_start"], "09:30")
        self.assertIn("still forming", "\n".join(ke.describe(r)))

    def test_range_forming_and_open_noise(self):
        r = at("2026-12-09 09:03")
        self.assertEqual((r["status"], r["phase"], r["market_phase"]), ("waiting", "open-noise", "OPEN_NOISE"))
        self.assertIn("open's noise", r["reason"])
        r = at("2026-12-09 09:12")
        self.assertEqual((r["phase"], r["market_phase"]), ("forming", "ACTIVE_ENTRY"))

    def test_pre_open(self):
        r = at("2026-12-09 08:45")
        self.assertEqual((r["status"], r["phase"], r["market_phase"]), ("waiting", "pre-open", "PRE_MARKET"))

    def test_volume_filter_moves_the_trigger(self):
        r = at("2026-12-09 10:10", min_volume_x=1.0)
        self.assertEqual(r["trigger"]["bar_start"], "10:00")
        self.assertEqual(r["trigger"]["volume_x"], 1.24)
        r = at("2026-12-09 09:50", min_volume_x=1.0)
        self.assertEqual(r["status"], "waiting")
        self.assertIn("under your 1.00x", r["reason"])

    def test_late_check_of_an_early_trigger_is_not_actionable(self):
        r = at("2026-12-09 09:50")
        self.assertEqual(r["status"], "triggered")
        self.assertEqual(r["minutes_since"], 15)
        self.assertFalse(r["actionable"])
        self.assertIn("A late entry is a different trade", "\n".join(ke.describe(r)))


class NoiseAndCutoff(unittest.TestCase):
    def test_noise_bar_above_the_level_never_triggers(self):
        r = at("2026-12-09 09:06", setup="level", level=71000)
        self.assertEqual(r["status"], "waiting")
        self.assertIn("open noise", r["reason"])
        r = at("2026-12-09 10:00", setup="level", level=71000)
        self.assertEqual(r["noise_skipped"], ["09:00"])
        self.assertEqual((r["trigger"]["bar_start"], r["trigger"]["time"]), ("09:25", "09:30"))
        self.assertIn("Ignored (open noise)", "\n".join(ke.describe(r)))

    def test_last_bar_that_closes_before_1450_counts(self):
        r = at("2026-12-09 14:46", setup="level", level=72800)
        self.assertEqual((r["trigger"]["bar_start"], r["trigger"]["time"]), ("14:40", "14:45"))
        self.assertTrue(r["actionable"])

    def test_a_bar_closing_at_1450_or_later_is_too_late(self):
        r = at("2026-12-09 15:00", setup="level", level=73000)
        self.assertEqual((r["status"], r["phase"]), ("expired", "after-cutoff"))
        self.assertEqual(r["late_skipped"], ["14:45", "14:50"])
        self.assertEqual(r["market_phase"], "LATE_NO_ENTRY")
        self.assertIn("14:50", r["reason"])
        self.assertIn("No entry on this setup today", "\n".join(ke.describe(r)))

    def test_a_trigger_seen_after_the_cutoff_says_do_not_enter(self):
        r = at("2026-12-09 14:55")
        self.assertEqual(r["status"], "triggered")
        self.assertFalse(r["actionable"])
        self.assertFalse(r["new_entries_allowed_now"])
        text = "\n".join(ke.describe(r))
        self.assertIn("do NOT enter", text)
        self.assertNotIn("/trader-exit", text)

    def test_closing_auction_bars_are_dropped(self):
        r = at("2026-12-09 15:30", setup="level", level=73400)
        self.assertEqual(r["auction_bars_dropped"], 1)
        self.assertEqual((r["status"], r["phase"]), ("expired", "after-close"))
        self.assertEqual(r["last"]["bar_start"], "15:15")

    def test_config_narrows_the_window(self):
        cfg = ke.read_config(None)
        cfg["no_entries_before"] = "09:40"
        r = at("2026-12-09 10:00", cfg=cfg)
        self.assertEqual(r["trigger"]["bar_start"], "09:40")

    def test_closed_day(self):
        doc = fx.chart(day=__import__("datetime").date(2026, 12, 25))
        r = at("2026-12-25 10:00", doc)
        self.assertEqual((r["status"], r["phase"]), ("no-data", "closed"))
        self.assertIn("Christmas", r["reason"])


class LateOpenDay(unittest.TestCase):
    DOC = fx.chart(day=fx.LATE_DAY, open_hour=10)

    def test_exam_day_range_and_trigger_move_an_hour(self):
        r = at("2026-11-19 10:40", self.DOC)
        self.assertEqual(r["opens"], "10:00")
        self.assertEqual(r["opening_range"]["high"], 71500)
        self.assertEqual(r["trigger"]["time"], "10:35")
        r = at("2026-11-19 10:03", self.DOC)
        self.assertEqual(r["market_phase"], "OPEN_NOISE")

    def test_exam_day_cutoff_is_1550(self):
        r = at("2026-11-19 15:46", self.DOC, setup="level", level=72800)
        self.assertEqual(r["trigger"]["time"], "15:45")
        r = at("2026-11-19 16:00", self.DOC, setup="level", level=73000)
        self.assertEqual(r["status"], "expired")
        self.assertEqual(r["no_entries_after"], "15:50")


class TickAlignment(unittest.TestCase):
    def test_off_tick_close_snaps_up_like_trader_budget(self):
        doc = fx.chart(overrides={30: (71900, 71300, 71650, 180000)})   # 71,650 is off the 100-won tick
        r = at("2026-12-09 09:35", doc)
        t = r["trigger"]
        self.assertFalse(t["on_tick"])
        self.assertEqual(t["price"], 71700)
        self.assertEqual(t["price"], krx.snap_to_krx_tick(71650, "buy"))
        self.assertEqual(t["tick"], 100)
        self.assertIn("rounds UP to 71,700 won", "\n".join(ke.describe(r)))

    def test_on_tick_close_is_unchanged(self):
        t = at("2026-12-09 09:35")["trigger"]
        self.assertTrue(t["on_tick"])
        self.assertEqual(t["price"], t["close"])


# ---------------------------------------------------------------- the CLI and the hand-off to trader-exit

class Cli(NoNetwork):
    def setUp(self):
        super().setUp()
        self.cwd = os.getcwd()
        self.work = tempfile.mkdtemp()
        os.chdir(self.work)
        self.data = fx.write(os.path.join(self.work, "bars"))

    def tearDown(self):
        os.chdir(self.cwd)
        shutil.rmtree(self.work)

    def test_check_writes_the_entry_and_exit_plans_on_the_tick(self):
        code, out, err = run(ke, ["check", "005930", "--now", "2026-12-09 09:35", "--offline", self.data, "--write"])
        self.assertEqual(code, 0, err)
        self.assertIn("TRIGGERED 09:35 KST at 71,600 won", out)
        self.assertIn("Nothing was placed", out)
        with open(os.path.join("trader", "entry.json")) as fh:
            doc = json.load(fh)
        self.assertEqual((doc["market"], doc["exchange"], doc["symbol"], doc["status"]),
                         ("KRX", "KOSPI", "005930", "triggered"))
        self.assertEqual((doc["time"], doc["bar_index"], doc["price"]), ("09:35", 6, 71600))
        self.assertEqual(doc["opening_range"], {"high": 71500, "low": 69800, "minutes": 15})
        self.assertTrue(doc["actionable"])
        # trader-exit reads it: entry stays 71,600 (already on the tick), or-mid 70,650 rounds DOWN to 70,600
        code, out, err = run(exitp, ["plan", "--from", "trader/entry.json", "--now", "2026-12-09 09:36", "--json"])
        self.assertEqual(code, 0, err)
        plan = json.loads(out)
        self.assertEqual((plan["market"], plan["entry"], plan["stop"]), ("KRX", 71600, 70600))
        self.assertEqual(plan["target"], 73600)
        for k in ("entry", "stop", "target"):
            self.assertTrue(krx.is_on_tick(plan[k]), k)

    def test_check_waiting_exits_1(self):
        code, out, _ = run(ke, ["check", "005930", "--now", "2026-12-09 09:30", "--offline", self.data])
        self.assertEqual(code, 1)
        self.assertIn("WAITING", out)

    def test_offline_file_without_now_reads_as_of_its_own_time(self):
        code, out, _ = run(ke, ["check", "005930", "--offline", self.data, "--json"])
        r = json.loads(out)
        self.assertEqual(r["now"], "2026-12-09 15:30:00")
        self.assertEqual(r["market_phase"], "CLOSED")
        self.assertFalse(r["actionable"])

    def test_refusals(self):
        code, _, err = run(ke, ["check", "005930", "--side", "short", "--offline", self.data])
        self.assertEqual(code, 1)
        self.assertIn("long side only", err)
        code, _, err = run(ke, ["check", "SAMSUNG", "--offline", self.data])
        self.assertIn("not a KRX code", err)
        code, _, err = run(ke, ["check", "005930", "--setup", "level", "--now", "2026-12-09 10:00",
                                "--offline", self.data])
        self.assertIn("--level", err)
        code, _, err = run(ke, ["check", "005930", "--exchange", "KOSDAQ", "--now", "2026-12-09 10:00",
                                "--offline", self.data])
        self.assertIn("005930.KQ", err)     # the KOSDAQ file is not there; nothing is fetched

    def test_watchlist_carries_the_scanner_flags(self):
        os.makedirs("trader")
        with open(os.path.join("trader", "watchlist.json"), "w") as fh:
            json.dump({"mode": "krx_liquidity", "hits": [
                {"symbol": "005930", "exchange": "KOSPI", "flags": ["vi"]},
                {"symbol": "000660", "exchange": "KOSPI", "flags": []}]}, fh)
        code, out, _ = run(ke, ["watchlist", "--now", "2026-12-09 09:35", "--offline", self.data])
        self.assertEqual(code, 0)
        self.assertIn("005930  TRIGGERED", out)
        self.assertIn("CAUTION: vi", out)
        self.assertIn("000660  ERROR", out)
        self.assertIn("Nothing was placed", out)


if __name__ == "__main__":
    unittest.main()
