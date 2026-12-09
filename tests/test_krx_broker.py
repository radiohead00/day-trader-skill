"""trader-broker on KRX (krx_broker.py): KIS order, revise / cancel and balance
requests, paper by default, the explicit yes, the live double confirmation,
the KRX tick grid and the Seoul clock. Offline: every KIS call goes to a fake
transport, and urllib is patched to fail the test if anything reaches it."""

import contextlib
import io
import json
import os
import shutil
import tempfile
import unittest
from unittest import mock

import krx_broker_fixtures as F
from _load import load

kb = load("trader-broker", "krx_broker")
tk = load("trader-broker", "ticket")


def no_network(*a, **k):
    raise AssertionError("a test tried to reach the network")


class Offline(unittest.TestCase):
    def setUp(self):
        p = mock.patch("urllib.request.urlopen", side_effect=no_network)
        p.start()
        self.addCleanup(p.stop)


# ---------------------------------------------------------------- pure functions

class ModeAndKeys(Offline):
    def test_paper_is_the_default(self):
        self.assertEqual(kb.resolve_mode({}, {}, {}), "paper")
        self.assertEqual(kb.resolve_mode({"paper": True}, {"KIS_IS_PAPER": "true"}, {}), "paper")
        s = kb.kis_settings({}, {}, {}, need_keys=False)
        self.assertEqual((s["mode"], s["base"]), ("paper", kb.KIS_PAPER))

    def test_live_needs_both_switches(self):
        self.assertEqual(kb.resolve_mode({"paper": False}, {"KIS_IS_PAPER": "false"}, {}), "live")
        s = kb.kis_settings({"paper": False}, {"KIS_IS_PAPER": "false"}, {}, need_keys=False)
        self.assertEqual(s["base"], kb.KIS_LIVE)

    def test_switches_that_disagree_refuse(self):
        for cfg, env in (({"paper": False}, {}), ({"paper": False}, {"KIS_IS_PAPER": "true"}),
                         ({}, {"KIS_IS_PAPER": "false"}), ({"paper": True}, {"KIS_IS_PAPER": "0"})):
            with self.assertRaises(kb.BrokerError):
                kb.resolve_mode(cfg, env, {})

    def test_paper_string_is_not_live(self):
        # only a JSON false turns the config live; "false" as a string stays paper (and then disagrees)
        self.assertEqual(kb.resolve_mode({"paper": "false"}, {}, {}), "paper")

    def test_account_split_and_mask(self):
        self.assertEqual(kb.parse_account("50123456-01"), ("50123456", "01"))
        self.assertEqual(kb.parse_account("5012345601"), ("50123456", "01"))
        self.assertEqual(kb.mask_account("50123456", "01"), "5012****-01")
        for bad in ("", "1234-01", "50123456-1", "abcdefgh-01"):
            with self.assertRaises(kb.BrokerError):
                kb.parse_account(bad)

    def test_missing_keys(self):
        with self.assertRaises(kb.BrokerError) as cm:
            kb.kis_settings({}, {}, {})
        self.assertIn("KIS_APP_KEY", str(cm.exception))

    def test_env_file_parsing(self):
        d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, d)
        with open(os.path.join(d, ".env"), "w") as fh:
            fh.write("# comment\nexport KIS_APP_KEY=\"k\"\nKIS_IS_PAPER='false'\n\nJUNK\n")
        env = kb.read_env(os.path.join(d, ".env"))
        self.assertEqual(env, {"KIS_APP_KEY": "k", "KIS_IS_PAPER": "false"})
        self.assertEqual(kb.read_env(os.path.join(d, "missing")), {})


class Validate(Offline):
    def test_the_example_is_valid(self):
        self.assertEqual(kb.validate_order(F.ORDER), [])

    def test_off_tick_prices(self):
        for k, v in (("limit_price", "70750"), ("stop_loss_stop_price", "70150"),
                     ("take_profit_limit_price", "71950"), ("limit_price", "70700.5")):
            o = dict(F.ORDER, **{k: v})
            bad = kb.validate_order(o)
            self.assertTrue(any("tick" in b for b in bad), (k, v, bad))

    def test_band_edges(self):
        self.assertEqual(kb.validate_order(dict(F.OTHER, limit_price="49950")), [])     # tick 50
        self.assertTrue(kb.validate_order(dict(F.OTHER, limit_price="50050")))          # tick 100 above 50,000
        self.assertEqual(kb.validate_order(dict(F.OTHER, limit_price="1999")), [])      # tick 1
        self.assertTrue(kb.validate_order(dict(F.OTHER, limit_price="2001")))           # tick 5

    def test_shape(self):
        cases = [dict(F.OTHER, symbol="AAPL"), dict(F.OTHER, market="US"), dict(F.OTHER, side="short"),
                 dict(F.OTHER, type="stop"), dict(F.OTHER, qty="1.5"), dict(F.OTHER, qty="0"),
                 dict(F.OTHER, notional="100000"), dict(F.OTHER, time_in_force="gtc"),
                 dict(F.OTHER, type="market"), dict(F.OTHER, limit_price=None)]
        for o in cases:
            self.assertTrue(kb.validate_order(o), o)
        self.assertEqual(kb.validate_order({"market": "KRX", "symbol": "005930", "side": "sell", "qty": "53",
                                            "type": "market", "time_in_force": "day"}), [])


class Requests(Offline):
    S_PAPER = {"mode": "paper", "base": kb.KIS_PAPER, "cano": "50123456", "prdt": "01",
               "app_key": F.KEY, "app_secret": F.SECRET}
    S_LIVE = dict(S_PAPER, mode="live", base=kb.KIS_LIVE)

    def test_limit_buy(self):
        r = kb.order_request(F.ORDER, self.S_PAPER)
        self.assertEqual((r["method"], r["path"], r["tr_id"]), ("POST", kb.ORDER_PATH, "VTTC0012U"))
        self.assertEqual(r["body"], {"CANO": "50123456", "ACNT_PRDT_CD": "01", "PDNO": "005930", "ORD_DVSN": "00",
                                     "ORD_QTY": "53", "ORD_UNPR": "70700", "EXCG_ID_DVSN_CD": "KRX"})
        self.assertEqual(kb.order_request(F.ORDER, self.S_LIVE)["tr_id"], "TTTC0012U")

    def test_market_sell(self):
        o = {"market": "KRX", "symbol": "005930", "side": "sell", "qty": "53", "type": "market"}
        r = kb.order_request(o, self.S_PAPER)
        self.assertEqual((r["tr_id"], r["body"]["ORD_DVSN"], r["body"]["ORD_UNPR"]), ("VTTC0011U", "01", "0"))
        self.assertEqual(kb.order_request(o, self.S_LIVE)["tr_id"], "TTTC0011U")

    def test_no_bracket_legs_are_sent(self):
        body = kb.order_request(F.ORDER, self.S_PAPER)["body"]
        self.assertNotIn("71900", json.dumps(body))
        self.assertNotIn("70100", json.dumps(body))

    def test_invalid_order_never_builds(self):
        with self.assertRaises(kb.BrokerError):
            kb.order_request(dict(F.ORDER, limit_price="70750"), self.S_PAPER)

    def test_revise_and_cancel_bodies(self):
        placed = {"broker_order_id": "0000117057", "kis_orgno": "00950", "type": "limit"}
        r = kb.rvsecncl_request(self.S_PAPER, placed, kb.REVISE, qty=53, price=70500, all_qty=True)
        self.assertEqual(r["tr_id"], "VTTC0013U")
        self.assertEqual({k: r["body"][k] for k in ("KRX_FWDG_ORD_ORGNO", "ORGN_ODNO", "RVSE_CNCL_DVSN_CD",
                                                    "ORD_UNPR", "QTY_ALL_ORD_YN", "ORD_QTY")},
                         {"KRX_FWDG_ORD_ORGNO": "00950", "ORGN_ODNO": "0000117057", "RVSE_CNCL_DVSN_CD": "01",
                          "ORD_UNPR": "70500", "QTY_ALL_ORD_YN": "Y", "ORD_QTY": "0"})
        c = kb.rvsecncl_request(self.S_LIVE, placed, kb.CANCEL, qty=20)
        self.assertEqual((c["tr_id"], c["body"]["RVSE_CNCL_DVSN_CD"], c["body"]["ORD_QTY"],
                          c["body"]["ORD_UNPR"], c["body"]["QTY_ALL_ORD_YN"]), ("TTTC0013U", "02", "20", "0", "N"))

    def test_balance_request_is_read_only(self):
        self.assertEqual(kb.balance_request(self.S_PAPER)["tr_id"], "VTTC8434R")
        self.assertEqual(kb.balance_request(self.S_LIVE)["tr_id"], "TTTC8434R")
        self.assertEqual(kb.balance_request(self.S_PAPER)["method"], "GET")

    def test_shown_masks_the_account(self):
        text = kb.shown(kb.order_request(F.ORDER, self.S_PAPER), self.S_PAPER)
        self.assertIn("5012****", text)
        self.assertNotIn("50123456", text)
        self.assertNotIn(F.KEY, text)

    def test_client_puts_keys_in_headers_only(self):
        fake = F.FakeTransport(F.ORDER_OK)
        doc = kb.KisClient(self.S_PAPER, fake).send(kb.order_request(F.ORDER, self.S_PAPER))
        self.assertEqual(kb.order_reply(doc)["odno"], "0000117057")
        token, call = fake.calls
        self.assertEqual(token["url"], kb.KIS_PAPER + "/oauth2/tokenP")
        self.assertEqual(call["url"], kb.KIS_PAPER + kb.ORDER_PATH)
        self.assertEqual((call["headers"]["tr_id"], call["headers"]["authorization"]), ("VTTC0012U", "Bearer fake-token"))
        self.assertNotIn(F.KEY, json.dumps(call["body"]))

    def test_order_reply_and_balance(self):
        self.assertFalse(kb.order_reply(F.ORDER_REFUSED)["ok"])
        self.assertIn("APBK0952", kb.order_reply(F.ORDER_REFUSED)["msg"])
        bal = kb.parse_balance(F.BALANCE)
        self.assertEqual(len(bal["positions"]), 1)                      # the 0-share row is dropped
        self.assertEqual(bal["positions"][0]["sellable"], 53)
        self.assertEqual((bal["cash"], bal["total"]), (1252338, 5015338))
        with self.assertRaises(kb.BrokerError):
            kb.parse_balance({"rt_cd": "1", "msg1": "x"})


class Yes(Offline):
    BATCH = ["005930", "035720"]

    def ok(self, reply, order=F.ORDER):
        return kb.parse_yes(reply, order, self.BATCH)[0]

    def test_explicit_yes(self):
        for r in ("yes", "Yes", "y", "네", "예", "yes 005930 53", "네 53주", "yes 70,700", "yes 40349",
                  "yes, 53 shares of 005930 at 70700"):
            self.assertTrue(self.ok(r), r)

    def test_not_a_yes(self):
        for r in ("", "sure", "ok", "좋아", "응", "go", "yes?", "네?", "yes to all", "네 전부", "네 다 해줘",
                  "yes but wait", "네 근데 잠깐", "yes 035720", "yes 54", "yes 70800", "yes if it dips"):
            self.assertFalse(self.ok(r), r)

    def test_a_six_digit_price_is_a_number_not_a_code(self):
        o = dict(F.OTHER, symbol="373220", limit_price="123000", qty="2")
        self.assertTrue(kb.parse_yes("yes 123000", o, ["373220"])[0])
        self.assertFalse(kb.parse_yes("yes 124000", o, ["373220"])[0])

    def test_max_loss(self):
        self.assertEqual(kb.max_loss(F.ORDER), (40349, 70100))           # trader-budget's number wins
        o = dict(F.ORDER, plan={})
        loss, stop = kb.max_loss(o)
        self.assertEqual(stop, 70100)
        self.assertEqual(loss, 40349)                                     # computed: 31,800 + 8,549 fees and tax
        self.assertEqual(kb.max_loss(dict(F.ORDER, side="sell"))[0], None)

    def test_plain_ticket(self):
        text = kb.plain(F.ORDER)
        for part in ("BUY 53 005930 (KOSPI), limit 70,700 won", "stop-loss 70,100 won", "take-profit 71,900 won",
                     "not sent to KIS", "40,349 won with fees and tax"):
            self.assertIn(part, text)
        self.assertNotIn("$", text)

    def test_phase_gate(self):
        now = lambda t: kb.clock(t)[0]
        self.assertIsNone(kb.phase_block(F.ORDER, now(F.ACTIVE), {}))
        for t in (F.OPEN_NOISE, F.LATE, F.CLOSED, "2026-12-09 08:50", "2026-12-12 10:00"):
            self.assertIsNotNone(kb.phase_block(F.ORDER, now(t), {}), t)
        sell = {"symbol": "005930", "side": "sell"}
        self.assertIsNone(kb.phase_block(sell, now("2026-12-09 15:20"), {}))   # FORCE_FLATTEN: a sell goes
        self.assertIsNotNone(kb.phase_block(sell, now(F.CLOSED), {}))
        self.assertIsNotNone(kb.phase_block(sell, now("2026-12-25 10:00"), {}))  # KRX holiday


# ---------------------------------------------------------------- the CLI, end to end

class Flow(Offline):
    def setUp(self):
        Offline.setUp(self)
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        self.p = lambda *n: os.path.join(self.d, *n)
        self.orders = [F.ORDER, F.OTHER]
        F.write(self.d, "orders.json", {"orders": self.orders})
        self.set_config(paper=True)
        F.write_env(self.d, paper=True)
        self.pass_risk()

    def set_config(self, paper):
        F.write(self.d, "config.json", {"market": "KRX", "exchange": "KOSPI", "paper": paper, "budget": 5000000})

    def pass_risk(self, verdict="PASS", date=F.DAY):
        F.write(self.d, "risk.json", {"date": date, "results": [
            {"fingerprint": tk.fingerprint(o), "verdict": verdict, "kind": "entry",
             "reasons": [] if verdict == "PASS" else ["window: closed"], "warnings": []} for o in self.orders]})

    def cli(self, *argv, transport=None, now=F.ACTIVE):
        cmd, rest = argv[0], list(argv[1:])
        args = [cmd, "--config", self.p("config.json"), "--state", self.p("state", "broker.json"),
                "--env", self.p(".env"), "--now", now]
        if cmd in ("show", "approve", "decline", "place"):
            args += ["--orders", self.p("orders.json"), "--risk", self.p("risk.json")]
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = kb.main(args + rest, environ={}, transport=transport)
        return code, out.getvalue(), err.getvalue()

    def state(self):
        with open(self.p("state", "broker.json")) as fh:
            return json.load(fh)["orders"]

    def approve(self, reply="yes", index="1"):
        return self.cli("approve", "--index", index, "--reply", reply)

    # -- show

    def test_show_paper_ticket(self):
        code, out, _ = self.cli("show")
        self.assertEqual(code, 0)
        for part in ("ORDER 1 of 2, PAPER account (KIS 모의투자), 5012****-01", "READY: trader-risk PASS",
                     "VTTC0012U", "\"ORD_UNPR\": \"70700\"", "not financial advice"):
            self.assertIn(part, out)
        self.assertNotIn(F.KEY, out)
        self.assertNotIn("50123456", out)

    def test_show_blocks_an_off_tick_order(self):
        self.orders = [dict(F.ORDER, limit_price="70750")]
        F.write(self.d, "orders.json", {"orders": self.orders})
        self.pass_risk()
        code, out, _ = self.cli("show")
        self.assertEqual(code, 1)
        self.assertIn("NOT VALID for KIS", out)

    def test_show_live_names_the_phrase(self):
        self.set_config(paper=False)
        F.write_env(self.d, paper=False)
        code, out, _ = self.cli("show", "--index", "1")
        self.assertIn("LIVE ACCOUNT, REAL MONEY (KIS 실전투자)", out)
        self.assertIn("LIVE 005930 53", out)
        self.assertIn("TTTC0012U", out)

    # -- approve

    def test_approve_records_the_reply(self):
        code, out, _ = self.approve("네 53주")
        self.assertEqual(code, 0, out)
        rec = self.state()[-1]
        self.assertEqual((rec["status"], rec["reply"], rec["mode"], rec["max_loss"], rec["kind"]),
                         ("approved", "네 53주", "paper", 40349, "entry"))
        self.assertTrue(rec["at"].endswith("+09:00"))

    def test_approve_refuses_a_vague_reply(self):
        code, out, _ = self.approve("sure")
        self.assertEqual(code, 1)
        self.assertIn("Not recorded", out)
        self.assertFalse(os.path.exists(self.p("state", "broker.json")))

    def test_approve_needs_a_pass_from_today(self):
        self.pass_risk(verdict="BLOCK")
        self.assertEqual(self.approve()[0], 1)
        self.pass_risk(date="2026-12-08")
        self.assertEqual(self.approve()[0], 1)

    # -- place

    def test_place_paper_after_the_yes(self):
        self.approve()
        fake = F.FakeTransport(F.ORDER_OK)
        code, out, err = self.cli("place", "--index", "1", transport=fake)
        self.assertEqual(code, 0, err)
        (call,) = fake.api_calls()
        self.assertEqual(call["url"], kb.KIS_PAPER + kb.ORDER_PATH)
        self.assertEqual(call["headers"]["tr_id"], "VTTC0012U")
        self.assertEqual(call["body"]["CANO"], "50123456")
        rec = self.state()[-1]
        self.assertEqual((rec["status"], rec["broker_order_id"], rec["kis_orgno"], rec["max_loss"]),
                         ("placed", "0000117057", "00950", 40349))
        self.assertIn("NOT at KIS", out)
        self.assertNotIn(F.SECRET, out + err)
        # the same order cannot go twice on one yes
        code, _, err = self.cli("place", "--index", "1", transport=F.FakeTransport(F.ORDER_OK))
        self.assertEqual(code, 1)
        self.assertIn("no yes recorded", err)

    def test_place_without_a_yes_sends_nothing(self):
        fake = F.FakeTransport(F.ORDER_OK)
        code, _, err = self.cli("place", "--index", "1", transport=fake)
        self.assertEqual(code, 1)
        self.assertEqual(fake.calls, [])
        self.assertIn("no yes recorded", err)

    def test_place_after_a_no_sends_nothing(self):
        self.cli("decline", "--index", "1")
        fake = F.FakeTransport(F.ORDER_OK)
        self.assertEqual(self.cli("place", "--index", "1", transport=fake)[0], 1)
        self.assertEqual(fake.calls, [])

    def test_place_when_the_risk_check_changed(self):
        self.approve()
        self.pass_risk(verdict="BLOCK")
        fake = F.FakeTransport(F.ORDER_OK)
        code, _, err = self.cli("place", "--index", "1", transport=fake)
        self.assertEqual(code, 1)
        self.assertEqual(fake.calls, [])

    def test_place_outside_the_entry_window(self):
        self.approve()
        for t in (F.OPEN_NOISE, F.LATE, F.CLOSED):
            fake = F.FakeTransport(F.ORDER_OK)
            code, _, err = self.cli("place", "--index", "1", transport=fake, now=t)
            self.assertEqual(code, 1, t)
            self.assertEqual(fake.calls, [], t)

    def test_dry_run_sends_and_records_nothing(self):
        self.approve()
        fake = F.FakeTransport(F.ORDER_OK)
        code, out, _ = self.cli("place", "--index", "1", "--dry-run", transport=fake)
        self.assertEqual(code, 0)
        self.assertIn("DRY RUN", out)
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.state()[-1]["status"], "approved")

    def test_live_needs_the_typed_phrase(self):
        self.set_config(paper=False)
        F.write_env(self.d, paper=False)
        self.approve()
        for phrase in (None, "LIVE", "live 005930 53", "LIVE 005930 54", "yes"):
            fake = F.FakeTransport(F.ORDER_OK)
            extra = ["--confirm-live", phrase] if phrase else []
            code, _, err = self.cli("place", "--index", "1", *extra, transport=fake)
            self.assertEqual(code, 1, phrase)
            self.assertEqual(fake.calls, [], phrase)
        fake = F.FakeTransport(F.ORDER_OK)
        code, out, err = self.cli("place", "--index", "1", "--confirm-live", "LIVE 005930 53", transport=fake)
        self.assertEqual(code, 0, err)
        (call,) = fake.api_calls()
        self.assertEqual((call["url"], call["headers"]["tr_id"]), (kb.KIS_LIVE + kb.ORDER_PATH, "TTTC0012U"))
        self.assertEqual(self.state()[-1]["mode"], "live")

    def test_a_paper_yes_does_not_carry_to_live(self):
        self.approve()
        self.set_config(paper=False)
        F.write_env(self.d, paper=False)
        fake = F.FakeTransport(F.ORDER_OK)
        code, _, err = self.cli("place", "--index", "1", "--confirm-live", "LIVE 005930 53", transport=fake)
        self.assertEqual(code, 1)
        self.assertIn("ask again", err)
        self.assertEqual(fake.calls, [])

    def test_disagreeing_switches_send_nothing(self):
        self.approve()
        F.write_env(self.d, paper=False)            # config still paper
        fake = F.FakeTransport(F.ORDER_OK)
        code, _, err = self.cli("place", "--index", "1", transport=fake)
        self.assertEqual(code, 1)
        self.assertIn("paper or live", err)
        self.assertEqual(fake.calls, [])

    def test_kis_refusal_is_recorded_and_not_retried(self):
        self.approve()
        code, out, _ = self.cli("place", "--index", "1", transport=F.FakeTransport(F.ORDER_REFUSED))
        self.assertEqual(code, 1)
        self.assertIn("Not retried", out)
        self.assertEqual(self.state()[-1]["status"], "failed")
        fake = F.FakeTransport(F.ORDER_OK)
        self.assertEqual(self.cli("place", "--index", "1", transport=fake)[0], 1)
        self.assertEqual(fake.calls, [])

    def test_network_error_is_unknown(self):
        self.approve()
        fake = F.FakeTransport(fail=kb.BrokerError("could not reach KIS: timed out"))
        code, out, _ = self.cli("place", "--index", "1", transport=fake)
        self.assertEqual(code, 1)
        self.assertIn("UNKNOWN", out)
        self.assertEqual(self.state()[-1]["status"], "unknown")

    def test_trader_risk_counts_the_placed_entry(self):
        self.approve()
        self.cli("place", "--index", "1", transport=F.FakeTransport(F.ORDER_OK))
        risk = load("trader-risk", "check")
        with open(self.p("state", "broker.json")) as fh:
            st = json.load(fh)
        placed = risk.placed_today(st, F.DAY)
        self.assertEqual([(r["symbol"], r["max_loss"]) for r in placed], [("005930", 40349)])

    # -- revise and cancel

    def placed(self):
        self.approve()
        self.assertEqual(self.cli("place", "--index", "1", transport=F.FakeTransport(F.ORDER_OK))[0], 0)

    def test_revise_lower_buy_snaps_to_tick(self):
        self.placed()
        fake = F.FakeTransport(F.REVISE_OK)
        code, out, err = self.cli("revise", "--odno", "0000117057", "--price", "70450", "--reply", "yes 70500",
                                  transport=fake)
        self.assertEqual(code, 0, out + err)
        self.assertIn("rounds to 70,500 won", out)
        (call,) = fake.api_calls()
        self.assertEqual((call["body"]["ORD_UNPR"], call["body"]["RVSE_CNCL_DVSN_CD"], call["headers"]["tr_id"]),
                         ("70500", "01", "VTTC0013U"))
        self.assertEqual(self.state()[-1]["status"], "revised")

    def test_revise_refusals(self):
        self.placed()
        for argv in (["--price", "70800", "--reply", "yes"],           # a higher buy price
                     ["--price", "70000", "--reply", "yes"],           # at or under the stop
                     ["--price", "70500", "--qty", "60", "--reply", "yes"]):  # more shares
            fake = F.FakeTransport(F.REVISE_OK)
            code, _, err = self.cli("revise", "--odno", "0000117057", *argv, transport=fake)
            self.assertEqual(code, 1, argv)
            self.assertEqual(fake.calls, [], argv)
        fake = F.FakeTransport(F.REVISE_OK)
        code, out, _ = self.cli("revise", "--odno", "0000117057", "--price", "70500", "--reply", "ok", transport=fake)
        self.assertEqual(code, 1)
        self.assertIn("Not sent", out)
        self.assertEqual(fake.calls, [])
        self.assertEqual(self.cli("revise", "--odno", "9999", "--price", "70500", "--reply", "yes")[0], 1)

    def test_cancel_all_then_nothing_left(self):
        self.placed()
        fake = F.FakeTransport(F.CANCEL_OK)
        code, _, err = self.cli("cancel", "--odno", "0000117057", "--reply", "네", transport=fake)
        self.assertEqual(code, 0, err)
        (call,) = fake.api_calls()
        self.assertEqual((call["body"]["RVSE_CNCL_DVSN_CD"], call["body"]["QTY_ALL_ORD_YN"]), ("02", "Y"))
        self.assertEqual(self.state()[-1]["status"], "canceled")
        code, _, err = self.cli("cancel", "--odno", "0000117057", "--reply", "yes", transport=F.FakeTransport())
        self.assertEqual(code, 1)
        self.assertIn("already canceled", err)

    def test_live_cancel_needs_its_phrase(self):
        self.set_config(paper=False)
        F.write_env(self.d, paper=False)
        self.approve()
        self.cli("place", "--index", "1", "--confirm-live", "LIVE 005930 53", transport=F.FakeTransport(F.ORDER_OK))
        fake = F.FakeTransport(F.CANCEL_OK)
        self.assertEqual(self.cli("cancel", "--odno", "0000117057", "--reply", "yes", transport=fake)[0], 1)
        self.assertEqual(fake.calls, [])
        code, _, err = self.cli("cancel", "--odno", "0000117057", "--reply", "yes", "--confirm-live",
                                "LIVE CANCEL 0000117057", transport=fake)
        self.assertEqual(code, 0, err)
        self.assertEqual(fake.api_calls()[0]["headers"]["tr_id"], "TTTC0013U")

    # -- balance, flatten, fill

    def test_balance_through_the_client(self):
        fake = F.FakeTransport(F.BALANCE)
        code, out, _ = self.cli("balance", transport=fake)
        self.assertEqual(code, 0)
        (call,) = fake.api_calls()
        self.assertEqual((call["method"], call["headers"]["tr_id"]), ("GET", "VTTC8434R"))
        self.assertIn("005930 삼성전자: 53 shares (53 sellable)", out)
        self.assertIn("5012****-01", out)
        self.assertNotIn("50123456", out)

    def test_flatten_from_a_saved_balance(self):
        bal = F.write(self.d, "balance.json", F.BALANCE)
        code, out, err = self.cli("flatten", "--symbol", "005930", "--offline", bal,
                                  "--orders", self.p("orders.json"), "--plan", self.p("none.json"),
                                  now="2026-12-09 15:16")
        self.assertEqual(code, 0, err)
        with open(self.p("orders.json")) as fh:
            (o,) = json.load(fh)["orders"]
        self.assertEqual((o["market"], o["exchange"], o["side"], o["qty"], o["type"]),
                         ("KRX", "KOSPI", "sell", "53", "market"))
        self.assertEqual(kb.validate_order(o), [])
        code, _, _ = self.cli("flatten", "--symbol", "035720", "--offline", bal,
                              "--orders", self.p("orders.json"), "--plan", self.p("none.json"))
        self.assertEqual(code, 1)                 # 0 shares held

    def test_fill_in_won(self):
        code, out, err = self.cli("fill", "--symbol", "005930", "--side", "buy", "--qty", "53", "--price", "70700",
                                  "--portfolio", self.p("portfolio.json"))
        self.assertEqual(code, 0, err)
        self.assertIn("Cash now 1,252,900 won", out)
        self.assertEqual(self.cli("fill", "--symbol", "005930", "--side", "buy", "--qty", "1.5", "--price",
                                  "70700", "--portfolio", self.p("portfolio.json"))[0], 1)


class Source(unittest.TestCase):
    def test_no_secrets_or_live_defaults_in_the_source(self):
        with open(os.path.join(os.path.dirname(kb.__file__), "krx_broker.py"), encoding="utf-8") as fh:
            src = fh.read()
        self.assertNotIn("\u2014", src)
        self.assertIn('"paper", True', src)            # a missing "paper" means paper


if __name__ == "__main__":
    unittest.main()
