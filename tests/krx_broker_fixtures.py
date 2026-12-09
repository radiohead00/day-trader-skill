"""Offline fixtures for trader-broker's KRX side (krx_broker.py): the order
trader-budget proposes for the 005930 example, a trader-risk PASS for it, KIS
replies shaped like the real ones, and a fake transport that records every
call. Nothing here touches the network; the keys and the account are fake.

The example (trader-budget/SKILL.md): 53 shares of 005930 (KOSPI), limit
70,700 won (tick 100), stop 70,100, target 71,900, max loss 40,349 won with
fees and tax. The day is Wednesday 2026-12-09; 09:21 KST is ACTIVE_ENTRY."""

import copy
import json
import os

DAY = "2026-12-09"
ACTIVE = "2026-12-09 09:21"
OPEN_NOISE = "2026-12-09 09:03"
LATE = "2026-12-09 14:55"
CLOSED = "2026-12-09 15:31"

KEY, SECRET, ACCOUNT = "fake-app-key-ABC123", "fake-app-secret-XYZ789", "50123456-01"

ORDER = {
    "market": "KRX", "exchange": "KOSPI", "symbol": "005930", "side": "buy", "qty": "53", "type": "limit",
    "limit_price": "70700", "time_in_force": "day", "order_class": "bracket",
    "take_profit_limit_price": "71900", "stop_loss_stop_price": "70100",
    "why": "opening-range breakout on 005930: 53 shares, bound by your position cap",
    "plan": {"entry": 70700, "stop": 70100, "target": 71900, "currency": "KRW", "risk_per_share": 600,
             "max_loss": 40349, "gross_loss": 31800},
}
OTHER = {"market": "KRX", "exchange": "KOSDAQ", "symbol": "035720", "side": "buy", "qty": "10", "type": "limit",
         "limit_price": "52000", "time_in_force": "day"}

ORDER_OK = {"rt_cd": "0", "msg_cd": "APBK0013", "msg1": "주문 전송 완료 되었습니다.",
            "output": {"KRX_FWDG_ORD_ORGNO": "00950", "ODNO": "0000117057", "ORD_TMD": "092101"}}
REVISE_OK = {"rt_cd": "0", "msg_cd": "APBK0013", "msg1": "정정 주문 전송 완료",
             "output": {"KRX_FWDG_ORD_ORGNO": "00950", "ODNO": "0000117058", "ORD_TMD": "093000"}}
CANCEL_OK = {"rt_cd": "0", "msg_cd": "APBK0013", "msg1": "취소 주문 전송 완료",
             "output": {"KRX_FWDG_ORD_ORGNO": "00950", "ODNO": "0000117059", "ORD_TMD": "093500"}}
ORDER_REFUSED = {"rt_cd": "1", "msg_cd": "APBK0952", "msg1": "주문가능금액을 초과 했습니다", "output": {}}
TOKEN_OK = {"access_token": "fake-token", "token_type": "Bearer", "expires_in": 86400}

BALANCE = {
    "rt_cd": "0", "msg_cd": "20310000", "msg1": "모의투자 조회가 완료되었습니다.",
    "output1": [
        {"pdno": "005930", "prdt_name": "삼성전자", "hldg_qty": "53", "ord_psbl_qty": "53",
         "pchs_avg_pric": "70700.0000", "prpr": "71000", "evlu_pfls_amt": "15900"},
        {"pdno": "035720", "prdt_name": "카카오", "hldg_qty": "0", "ord_psbl_qty": "0",
         "pchs_avg_pric": "0", "prpr": "52000", "evlu_pfls_amt": "0"},
    ],
    "output2": [{"dnca_tot_amt": "1252338", "prvs_rcdl_excc_amt": "1252338", "tot_evlu_amt": "5015338"}],
}


class FakeTransport(object):
    """Stands in for the network: answers the token call, then replies in order."""

    def __init__(self, *replies, fail=None):
        self.replies = list(replies)
        self.calls = []
        self.fail = fail

    def __call__(self, method, url, headers, body):
        self.calls.append({"method": method, "url": url, "headers": dict(headers), "body": copy.deepcopy(body)})
        if url.endswith("/oauth2/tokenP"):
            return dict(TOKEN_OK)
        if self.fail:
            raise self.fail
        return self.replies.pop(0)

    def api_calls(self):
        return [c for c in self.calls if not c["url"].endswith("/oauth2/tokenP")]


def write(folder, name, data):
    path = os.path.join(folder, name)
    d = os.path.dirname(path)
    if d and not os.path.isdir(d):
        os.makedirs(d)
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    return path


def write_env(folder, paper=True):
    path = os.path.join(folder, ".env")
    with open(path, "w", encoding="utf-8") as fh:
        fh.write("KIS_APP_KEY=%s\nKIS_APP_SECRET=%s\nKIS_ACCOUNT_NO=%s\nKIS_IS_PAPER=%s\n"
                 % (KEY, SECRET, ACCOUNT, "true" if paper else "false"))
    return path
