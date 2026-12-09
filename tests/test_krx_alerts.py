"""trader-alerts on KRX (krx_alerts.py): stop / target / near-stop / loss-limit /
price-limit / phase alerts on the KRX tick grid and the Seoul clock, the message
text, and Telegram / Discord delivery. Offline: every send goes to a fake
transport, and urllib is patched to fail the test if anything reaches it.

The example is the 005930 plan from trader-exit / trader-broker: entry 70,700,
stop 70,100, target 71,900, flat by 15:15, Wednesday 2026-12-09 (KOSPI)."""

import calendar
import contextlib
import datetime
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

from _load import ROOT, load

ka = load("trader-alerts", "krx_alerts")
krx = ka.krx

DAY = "2026-12-09"
TOKEN = "123456789:AAFakeTelegramTokenForTests_abcdef"
CHAT = "987654321"
HOOK = "https://discord.com/api/webhooks/111222333/fake-webhook-secret-wxyz"
PLAN = {"created_by": "trader-exit", "market": "KRX", "exchange": "KOSPI", "currency": "KRW", "symbol": "005930",
        "side": "buy", "date": DAY, "entry": 70700, "stop": 70100, "stop_label": "opening-range low",
        "target": 71900, "target_label": "2R", "flat_by": "15:15"}
CFG = {"market": "KRX", "max_loss_per_trade_krw": 50000, "fee_rate": 0.00015, "flat_by": "15:15"}


def utc(kst_text):
    return krx.parse_now_kst(kst_text)


def status(kst_text):
    return ka.market_status(utc(kst_text))


def quote(price, prev=70500, at="2026-12-09 10:10"):
    return {"symbol": "005930", "price": price, "prev_close": prev,
            "time": utc(at).strftime("%Y-%m-%dT%H:%M:%SZ"), "source": "test"}


def plan_rules(qty=None, plan=None):
    rules, _ = ka.rules_from_plan(plan or PLAN, CFG, qty)
    return rules


def yahoo_doc(price, prev, at_kst):
    ts = calendar.timegm(utc(at_kst).timetuple())
    return {"chart": {"result": [{"meta": {"currency": "KRW", "symbol": "005930.KS", "regularMarketPrice": price,
                                           "previousClose": prev, "regularMarketTime": ts},
                                  "indicators": {"quote": [{"open": [70600.0]}]}}], "error": None}}


def no_network(*a, **k):
    raise AssertionError("a test tried to reach the network")


class FakeTransport(object):
    """Records every POST; replies from a queue (default: each service's success)."""

    def __init__(self, replies=None, raise_exc=None):
        self.calls = []
        self.replies = list(replies or [])
        self.raise_exc = raise_exc

    def __call__(self, url, payload, timeout=10):
        self.calls.append((url, payload))
        if self.raise_exc:
            raise self.raise_exc
        if self.replies:
            return self.replies.pop(0)
        if "api.telegram.org" in url:
            return 200, json.dumps({"ok": True, "result": {"message_id": 1}})
        return 204, ""


class Offline(unittest.TestCase):
    def setUp(self):
        for target in ("urllib.request.urlopen",):
            p = mock.patch(target, side_effect=no_network)
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch.object(ka.al, "_urlopen", side_effect=no_network)
        p.start()
        self.addCleanup(p.stop)


# ---------------------------------------------------------------- ticks and limits

class TicksAndLimits(Offline):
    def test_levels_snap_to_the_krx_tick(self):
        self.assertEqual(ka.snap_level(70150, "stop"), (70100, True))
        self.assertEqual(ka.snap_level(71950, "target"), (71900, True))
        self.assertEqual(ka.snap_level(70100, "stop"), (70100, False))
        self.assertEqual(ka.snap_level(4997, "below"), (4995, True))

    def test_ticks_between_crosses_bands(self):
        self.assertEqual(ka.ticks_between(70100, 70400, 5), 3)
        # 49,900 -> 49,950 -> 50,000 (tick 50) -> 50,100 (tick 100)
        self.assertEqual(ka.ticks_between(49900, 50100, 5), 3)
        # counting stops past the limit, so a far price never loops long
        self.assertEqual(ka.ticks_between(1000, 900000, 3), 4)

    def test_price_limits(self):
        self.assertEqual(ka.price_limits(70000), (49000, 91000))
        self.assertEqual(ka.price_limits(1000), (700, 1300))
        # 49,950 x 30 % = 14,985, cut to the base tick 50 -> 14,950
        self.assertEqual(ka.price_limits(49950), (35000, 64900))
        for base in (1234, 8765, 49950, 70000, 187300, 612000):
            lo, hi = ka.price_limits(base)
            self.assertTrue(krx.is_on_tick(lo) and krx.is_on_tick(hi), base)
            self.assertTrue(lo < base < hi, base)


# ---------------------------------------------------------------- rules

class Rules(Offline):
    def test_plan_gives_four_dated_alerts(self):
        rules = plan_rules()
        self.assertEqual([r["id"] for r in rules],
                         ["005930-plan-stop", "005930-plan-target", "005930-near-stop", "005930-flat-by"])
        self.assertTrue(all(r["date"] == DAY for r in rules))
        self.assertEqual(rules[0]["price"], 70100)
        self.assertEqual(rules[1]["price"], 71900)
        self.assertEqual((rules[2]["stop"], rules[2]["ticks"]), (70100, 3))
        self.assertEqual((rules[3]["at"], rules[3]["before_close"]), ("15:15", True))

    def test_off_tick_plan_levels_snap_with_a_note(self):
        plan = dict(PLAN, stop=70150, target=71980)
        rules, notes = ka.rules_from_plan(plan, CFG)
        self.assertEqual((rules[0]["price"], rules[1]["price"]), (70100, 71900))
        self.assertEqual(len(notes), 2)

    def test_qty_adds_a_loss_limit(self):
        rules = plan_rules(qty=53)
        ll = rules[-1]
        self.assertEqual((ll["type"], ll["entry"], ll["qty"], ll["max_loss_krw"]), ("loss_limit", 70700, 53, 50000))
        with self.assertRaises(ka.AlertError):
            ka.rules_from_plan(PLAN, {}, 53)

    def test_bad_plans_are_refused(self):
        for plan in (dict(PLAN, market="US", symbol="TSLA"), dict(PLAN, symbol="TSLA"),
                     dict(PLAN, stop=72000), dict(PLAN, target=None)):
            with self.assertRaises(ka.AlertError):
                ka.rules_from_plan(plan, CFG)

    def test_validate_refuses_off_tick_and_bad_codes(self):
        for r in ({"id": "x", "type": "stop", "symbol": "005930", "price": 70150},
                  {"id": "x", "type": "stop", "symbol": "TSLA", "price": 70100},
                  {"id": "x", "type": "stop", "symbol": "005930", "exchange": "NYSE", "price": 70100},
                  {"id": "x", "type": "phase", "phase": "LUNCH"},
                  {"id": "x", "type": "loss_limit", "symbol": "005930", "entry": 70700, "qty": 0, "max_loss_krw": 1},
                  {"id": "x", "type": "bracket", "symbol": "005930"}):
            with self.assertRaises(ka.AlertError):
                ka.validate(r)


# ---------------------------------------------------------------- evaluate

class Evaluate(Offline):
    def ev(self, rules, quotes, at, state=None, cfg=None):
        return ka.evaluate(rules, quotes, status(at), state or {}, utc(at), cfg or CFG)

    def test_nothing_between_stop_and_target(self):
        rings, warnings, state = self.ev(plan_rules(), {"005930": quote(71000)}, "2026-12-09 10:12")
        self.assertEqual(rings, [])
        self.assertEqual(warnings, [])
        self.assertIn("last_check", state)

    def test_stop_rings_once_and_says_nothing_was_sold(self):
        rings, _, state = self.ev(plan_rules(), {"005930": quote(70000)}, "2026-12-09 10:12")
        stop = [r for r in rings if r["kind"] == "stop"]
        self.assertEqual(len(stop), 1)
        msg = stop[0]["message"]
        self.assertIn("70,000 won", msg)
        self.assertIn("70,100 won", msg)
        self.assertIn("NOT at the broker", msg)
        self.assertIn("krx_broker.py flatten --symbol 005930", msg)
        self.assertIn("your yes", msg)
        again, _, _ = self.ev(plan_rules(), {"005930": quote(69900, at="2026-12-09 10:20")}, "2026-12-09 10:20", state)
        self.assertEqual([r for r in again if r["kind"] == "stop"], [])

    def test_stop_at_exactly_the_level_rings(self):
        rings, _, _ = self.ev(plan_rules(), {"005930": quote(70100)}, "2026-12-09 10:12")
        self.assertIn("stop", [r["kind"] for r in rings])

    def test_rearm_rings_again_after_the_price_crosses_back(self):
        rule = [{"id": "s", "type": "stop", "symbol": "005930", "price": 70100, "rearm": True}]
        r1, _, st = self.ev(rule, {"005930": quote(70000)}, "2026-12-09 10:00")
        r2, _, st = self.ev(rule, {"005930": quote(70500, at="2026-12-09 10:10")}, "2026-12-09 10:10", st)
        r3, _, st = self.ev(rule, {"005930": quote(70100, at="2026-12-09 10:20")}, "2026-12-09 10:20", st)
        self.assertEqual((len(r1), len(r2), len(r3)), (1, 0, 1))

    def test_target(self):
        rings, _, _ = self.ev(plan_rules(), {"005930": quote(71900)}, "2026-12-09 10:12")
        self.assertEqual([r["kind"] for r in rings], ["target"])
        self.assertIn("nothing was sold", rings[0]["message"])

    def test_near_stop_counts_ticks(self):
        rings, _, _ = self.ev(plan_rules(), {"005930": quote(70300)}, "2026-12-09 10:12")
        self.assertEqual([r["kind"] for r in rings], ["near_stop"])
        self.assertIn("2 tick(s) above the stop 70,100 won", rings[0]["message"])
        rings, _, _ = self.ev(plan_rules(), {"005930": quote(70500)}, "2026-12-09 10:12")
        self.assertEqual(rings, [])

    def test_loss_limit_uses_fees_and_tax(self):
        rules = [r for r in plan_rules(qty=53) if r["type"] == "loss_limit"]
        warn_at = 50000 * 0.80
        for price in (70500, 70300, 70200, 70100, 70000):
            net = krx.calc_krx_round_trip_cost(70700, price, 53, "KOSPI", 0.00015)
            rings, _, _ = self.ev(rules, {"005930": quote(price)}, "2026-12-09 10:12")
            self.assertEqual(bool(rings), -net["net_pnl"] >= warn_at, price)
            if rings:
                self.assertIn("{:,} won net".format(-net["net_pnl"]), rings[0]["message"])
                self.assertIn("tax {:,} won".format(net["sell_tax"]), rings[0]["message"])
        # gross alone (53 x 600 = 31,800) is under 40,000: only the costs push 70,100 over
        net = krx.calc_krx_round_trip_cost(70700, 70100, 53, "KOSPI", 0.00015)
        self.assertLess(53 * 600, warn_at)
        self.assertGreaterEqual(-net["net_pnl"], warn_at)

    def test_limit_near_upper_and_lower(self):
        rule = [{"id": "lim", "type": "limit_near", "symbol": "005930", "pct": 2}]
        rings, _, st = self.ev(rule, {"005930": quote(89500, prev=70000)}, "2026-12-09 10:12")
        self.assertEqual([r["id"] for r in rings], ["lim:upper"])
        self.assertIn("91,000 won", rings[0]["message"])
        self.assertIn("VI", rings[0]["message"])
        again, _, _ = self.ev(rule, {"005930": quote(90000, prev=70000)}, "2026-12-09 10:20", st)
        self.assertEqual(again, [])
        low, _, _ = self.ev(rule, {"005930": quote(49900, prev=70000)}, "2026-12-09 10:12")
        self.assertEqual([r["id"] for r in low], ["lim:lower"])
        none, _, _ = self.ev(rule, {"005930": quote(87000, prev=70000)}, "2026-12-09 10:12")
        self.assertEqual(none, [])

    def test_pct_move(self):
        rule = [{"id": "m", "type": "pct_move", "symbol": "005930", "pct": 3, "direction": "down"}]
        rings, _, _ = self.ev(rule, {"005930": quote(68300, prev=70500)}, "2026-12-09 10:12")
        self.assertEqual(len(rings), 1)
        rings, _, _ = self.ev(rule, {"005930": quote(72700, prev=70500)}, "2026-12-09 10:12")
        self.assertEqual(rings, [])

    def test_phase_force_flatten_and_exam_day(self):
        rule = [{"id": "ff", "type": "phase", "phase": "FORCE_FLATTEN"}]
        self.assertEqual(self.ev(rule, {}, "2026-12-09 15:14")[0], [])
        rings, _, st = self.ev(rule, {}, "2026-12-09 15:15")
        self.assertEqual(len(rings), 1)
        self.assertIn("15:30 close", rings[0]["message"])
        self.assertEqual(self.ev(rule, {}, "2026-12-09 15:20", st)[0], [])
        self.assertEqual(self.ev(rule, {}, "2026-11-19 15:20")[0], [])
        self.assertEqual(len(self.ev(rule, {}, "2026-11-19 16:15")[0]), 1)

    def test_flat_by_moves_with_a_late_close(self):
        rules = [r for r in plan_rules(plan=dict(PLAN, date="2026-11-19")) if r["type"] == "time"]
        self.assertEqual(self.ev(rules, {}, "2026-11-19 15:20")[0], [])
        rings = self.ev(rules, {}, "2026-11-19 16:15")[0]
        self.assertEqual(len(rings), 1)
        self.assertIn("set for 16:15", rings[0]["message"])
        rings = self.ev([r for r in plan_rules() if r["type"] == "time"], {}, "2026-12-09 15:15")[0]
        self.assertIn("set for 15:15", rings[0]["message"])

    def test_dated_rules_and_holidays_stay_quiet(self):
        nxt = self.ev(plan_rules(), {"005930": quote(60000, at="2026-12-10 10:10")}, "2026-12-10 10:12")[0]
        self.assertEqual(nxt, [])
        xmas = [{"id": "t", "type": "time", "at": "15:15"}, {"id": "p", "type": "phase", "phase": "OPEN_NOISE"}]
        self.assertEqual(self.ev(xmas, {}, "2026-12-25 15:20")[0], [])

    def test_stale_and_missing_quotes_are_warned(self):
        _, warnings, _ = self.ev(plan_rules(), {"005930": quote(71000, at="2026-12-09 09:30")}, "2026-12-09 10:12")
        self.assertEqual(len(warnings), 1)
        self.assertIn("42 min old", warnings[0])
        _, warnings, _ = self.ev(plan_rules(), {}, "2026-12-09 10:12")
        self.assertIn("005930: no quote", warnings[0])


# ---------------------------------------------------------------- text

class Text(Offline):
    def test_message_has_header_lines_and_footer(self):
        rings, warnings, _ = ka.evaluate(plan_rules(), {"005930": quote(70000, at="2026-12-09 09:40")},
                                         status("2026-12-09 10:12"), {}, utc("2026-12-09 10:12"), CFG)
        text = ka.format_alert_text(rings, warnings, status("2026-12-09 10:12"))
        lines = text.split("\n")
        self.assertEqual(lines[0], "[trader-alerts KRX] 2026-12-09 10:12 KST, ACTIVE_ENTRY")
        self.assertTrue(any(x.startswith("ALERT 005930 is 70,000 won") for x in lines))
        self.assertTrue(any(x.startswith("warning: 005930 quote is 32 min old") for x in lines))
        self.assertIn("nothing was sold", lines[-1])
        self.assertIn("never live", lines[-1])
        self.assertNotIn("\u2014", text)

    def test_split_text_keeps_every_character_under_the_limit(self):
        text = "\n".join(["line %03d %s" % (i, "x" * 60) for i in range(80)] + ["y" * 4500])
        for limit in (ka.DISCORD_LIMIT, ka.TELEGRAM_LIMIT):
            parts = ka.split_text(text, limit)
            self.assertTrue(all(len(p) <= limit for p in parts))
            self.assertEqual("".join(parts).replace("\n", ""), text.replace("\n", ""))
        self.assertEqual(ka.split_text("short", 2000), ["short"])


# ---------------------------------------------------------------- notifiers

class Notifiers(Offline):
    def test_telegram_payload_is_plain_text(self):
        t = FakeTransport()
        ka.TelegramNotifier(TOKEN, CHAT, t).send("hello 005930")
        url, payload = t.calls[0]
        self.assertEqual(url, "https://api.telegram.org/bot%s/sendMessage" % TOKEN)
        self.assertEqual(payload, {"chat_id": CHAT, "text": "hello 005930", "disable_web_page_preview": True})
        self.assertNotIn("parse_mode", payload)

    def test_telegram_refusal_never_shows_the_token(self):
        t = FakeTransport([(401, json.dumps({"ok": False, "description": "Unauthorized"}))])
        with self.assertRaises(ka.NotifyError) as cm:
            ka.TelegramNotifier(TOKEN, CHAT, t).send("x")
        self.assertIn("Unauthorized", str(cm.exception))
        self.assertNotIn(TOKEN.split(":")[1], str(cm.exception))
        self.assertNotIn(TOKEN.split(":")[1], ka.TelegramNotifier(TOKEN, CHAT, t).label())

    def test_discord_never_pings_and_splits(self):
        t = FakeTransport()
        d = ka.DiscordNotifier(HOOK, t)
        d.send("\n".join(["line %d %s" % (i, "z" * 90) for i in range(60)]))
        self.assertGreater(len(t.calls), 1)
        for url, payload in t.calls:
            self.assertEqual(url, HOOK)
            self.assertEqual(payload["allowed_mentions"], {"parse": []})
            self.assertLessEqual(len(payload["content"]), ka.DISCORD_LIMIT)
        self.assertNotIn("fake-webhook-secret", d.label())

    def test_discord_rate_limit_is_an_error(self):
        t = FakeTransport([(429, json.dumps({"message": "You are being rate limited.", "retry_after": 1.5}))])
        with self.assertRaises(ka.NotifyError) as cm:
            ka.DiscordNotifier(HOOK, t).send("x")
        self.assertIn("retry after 1.5s", str(cm.exception))

    def test_bad_settings_are_refused(self):
        for bad in ("http://discord.com/api/webhooks/1/x", "https://evil.example.com/api/webhooks/1/x",
                    "https://discord.com/channels/1/2"):
            with self.assertRaises(ka.NotifyError):
                ka.DiscordNotifier(bad)
        with self.assertRaises(ka.NotifyError):
            ka.TelegramNotifier("not-a-token", CHAT)
        with self.assertRaises(ka.NotifyError):
            ka.TelegramNotifier(TOKEN, "chat; drop")

    def test_build_from_env(self):
        self.assertEqual(ka.build_notifiers({}, {}), ([], []))
        ns, probs = ka.build_notifiers({"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": CHAT,
                                        "DISCORD_WEBHOOK_URL": HOOK}, {})
        self.assertEqual(([n.name for n in ns], probs), (["telegram", "discord"], []))
        ns, probs = ka.build_notifiers({"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": CHAT,
                                        "DISCORD_WEBHOOK_URL": HOOK, "ALERTS_CHANNELS": "discord"}, {})
        self.assertEqual([n.name for n in ns], ["discord"])
        ns, probs = ka.build_notifiers({"TELEGRAM_BOT_TOKEN": TOKEN}, {})
        self.assertEqual(ns, [])
        self.assertEqual(len(probs), 1)
        ns, probs = ka.build_notifiers({"ALERTS_CHANNELS": "telegram,slack"}, {})
        self.assertEqual(len(probs), 2)
        # .env wins over the environment
        ns, _ = ka.build_notifiers({"DISCORD_WEBHOOK_URL": HOOK}, {"DISCORD_WEBHOOK_URL": "https://x.invalid/"})
        self.assertEqual(ns[0].url(), HOOK)

    def test_deliver_never_raises(self):
        boom = FakeTransport(raise_exc=RuntimeError("socket bug"))
        res = ka.deliver("x", [ka.TelegramNotifier(TOKEN, CHAT, boom), ka.DiscordNotifier(HOOK, FakeTransport())])
        self.assertEqual([(r["channel"], r["ok"]) for r in res], [("telegram", False), ("discord", True)])

    def test_urllib_post_errors_hide_the_url(self):
        import urllib.error
        with mock.patch("urllib.request.urlopen", side_effect=urllib.error.URLError("no route")):
            with self.assertRaises(ka.NotifyError) as cm:
                ka.urllib_post("https://api.telegram.org/bot%s/sendMessage" % TOKEN, {"text": "x"})
        self.assertNotIn(TOKEN, str(cm.exception))


# ---------------------------------------------------------------- the command line

class Cli(Offline):
    def setUp(self):
        super(Cli, self).setUp()
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        os.makedirs(os.path.join(self.tmp, "trader"))
        os.makedirs(os.path.join(self.tmp, "quotes"))
        self.p = lambda *x: os.path.join(self.tmp, *x)
        with open(self.p("trader", "plan.json"), "w") as fh:
            json.dump(PLAN, fh)
        with open(self.p("trader", "config.json"), "w") as fh:
            json.dump(CFG, fh)
        with open(self.p(".env"), "w") as fh:
            fh.write("# test only\nTELEGRAM_BOT_TOKEN=%s\nTELEGRAM_CHAT_ID=%s\nexport DISCORD_WEBHOOK_URL=\"%s\"\n"
                     % (TOKEN, CHAT, HOOK))
        self.set_quote(71000, "2026-12-09 10:10")

    def set_quote(self, price, at):
        with open(self.p("quotes", "yahoo-005930.KS.json"), "w") as fh:
            json.dump(yahoo_doc(float(price), 70500.0, at), fh)

    def run_cli(self, *args, transport=None, environ=None):
        base = ["--rules", self.p("trader", "krx_alerts.json"), "--state", self.p("trader", "state", "a.json"),
                "--plan", self.p("trader", "plan.json"), "--config", self.p("trader", "config.json"),
                "--env", self.p(".env")]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = ka.main(base + list(args), environ=environ or {}, transport=transport)
        return code, out.getvalue() + err.getvalue()

    def check(self, now, *extra, transport=None):
        return self.run_cli("--now", now, "check", "--offline", self.p("quotes"),
                            "--prices-out", self.p("trader", "prices.json"), *extra, transport=transport)

    def state(self):
        with open(self.p("trader", "state", "a.json")) as fh:
            return json.load(fh)

    def test_add_check_send_once(self):
        code, out = self.run_cli("add", "--from-plan", "--qty", "53")
        self.assertEqual(code, 0, out)
        self.assertIn("005930-plan-stop: 005930 stop 70,100 won, on 2026-12-09", out)
        self.assertIn("005930-loss-limit", out)
        t = FakeTransport()
        code, out = self.check("2026-12-09 10:12", transport=t)
        self.assertEqual(code, 1, out)
        self.assertIn("Nothing hit. 5 rule(s) watched today, 005930 71,000 won.", out)
        self.assertEqual(t.calls, [])
        self.set_quote(70000, "2026-12-09 10:20")
        code, out = self.check("2026-12-09 10:21", transport=t)
        self.assertEqual(code, 0, out)
        self.assertIn("ALERT 005930 is 70,000 won: at or below your stop 70,100 won", out)
        self.assertIn("notify: telegram sent", out)
        self.assertIn("notify: discord sent", out)
        self.assertEqual(len(t.calls), 2)
        self.assertIn("ALERT 005930 is 70,000 won", t.calls[0][1]["text"])
        self.assertEqual(t.calls[0][1]["text"], t.calls[1][1]["content"])
        for secret in (TOKEN, "fake-webhook-secret"):
            self.assertNotIn(secret, out)
        with open(self.p("trader", "prices.json")) as fh:
            self.assertEqual(json.load(fh)["prices"]["005930"], 70000)
        code, out = self.check("2026-12-09 10:25", transport=t)
        self.assertEqual((code, len(t.calls)), (1, 2))

    def test_no_send_sends_nothing(self):
        self.run_cli("add", "--from-plan")
        self.set_quote(70000, "2026-12-09 10:20")
        t = FakeTransport()
        code, out = self.check("2026-12-09 10:21", "--no-send", transport=t)
        self.assertEqual(code, 0)
        self.assertEqual(t.calls, [])
        self.assertIn("--no-send, nothing was sent", out)

    def test_failed_send_is_retried_then_dropped(self):
        self.run_cli("add", "--from-plan")
        self.set_quote(70000, "2026-12-09 10:20")
        fail = (500, json.dumps({"ok": False, "description": "Internal Server Error"}))
        t = FakeTransport([fail])            # telegram fails once, discord ok
        code, out = self.check("2026-12-09 10:21", transport=t)
        self.assertIn("notify: telegram FAILED", out)
        self.assertEqual([o["channels"] for o in self.state()["outbox"]], [["telegram"]])
        code, out = self.check("2026-12-09 10:26", transport=t)
        self.assertIn("notify: telegram sent (retry)", out)
        self.assertEqual(self.state()["outbox"], [])
        # a channel that keeps failing is dropped after MAX_ATTEMPTS
        self.run_cli("reset", "005930-plan-stop")
        bad = FakeTransport([fail] * 10)
        for i, now in enumerate(("2026-12-09 10:30", "2026-12-09 10:35", "2026-12-09 10:40")):
            code, out = self.check(now, transport=bad)
        self.assertIn("gave up on an alert", out)
        self.assertEqual(self.state()["outbox"], [])

    def test_no_channels_is_said_plainly(self):
        os.remove(self.p(".env"))
        self.run_cli("add", "--from-plan")
        self.set_quote(70000, "2026-12-09 10:20")
        code, out = self.check("2026-12-09 10:21", transport=FakeTransport())
        self.assertEqual(code, 0)
        self.assertIn("no Telegram or Discord set in .env", out)

    def test_channels_are_masked(self):
        code, out = self.run_cli("channels")
        self.assertEqual(code, 0, out)
        self.assertIn("ready: telegram (chat 9876*****)", out)
        self.assertIn("ready: discord (webhook ****wxyz)", out)
        self.assertNotIn(TOKEN, out)

    def test_manual_add_snaps_and_list_reset(self):
        code, out = self.run_cli("add", "--symbol", "035720", "--exchange", "KOSDAQ", "--stop", "48975")
        self.assertEqual(code, 0, out)
        self.assertIn("snapped to 48,950 won", out)
        code, out = self.run_cli("add", "--symbol", "TSLA", "--stop", "358.32")
        self.assertEqual(code, 2)
        self.assertIn("six-character KRX code", out)
        code, out = self.run_cli("list")
        self.assertIn("035720-stop-48950", out)
        code, out = self.run_cli("reset", "035720-stop-48950")
        self.assertIn("had not rung", out)


class SkillDoc(unittest.TestCase):
    def test_krx_section_sits_right_before_safety(self):
        with open(os.path.join(ROOT, "trader-alerts", "SKILL.md"), encoding="utf-8") as fh:
            text = fh.read()
        k = text.index("## KRX (KOSPI / KOSDAQ)")
        s = text.index("## Safety")
        self.assertLess(k, s)
        self.assertNotIn("\n## ", text[k + 3:s])
        low = " ".join(text.lower().split())
        for phrase in ("not financial advice", "never set an order tool to \"always allow\"",
                       "kis has no bracket order", "krx_alerts.py", "telegram_bot_token", "discord_webhook_url"):
            self.assertIn(phrase, low)


if __name__ == "__main__":
    unittest.main()
