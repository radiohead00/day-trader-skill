"""Select KRX (KOSPI/KOSDAQ) candidates from foreign/institution flow, MA20 cross and RSI.

Usage:
    python3 krx_select.py 005930 000660 --offline DIR --json
    python3 krx_select.py 005930 --days 20 --rsi-period 14 --max-rsi 70 --offline DIR

Every number is computed here, deterministically. Claude only reads the output.

Pipeline per code:
  1. Hard cutoffs (checked before any scoring, each one forces score=0):
     - insufficient_data: fewer than max(days, rsi_period, 20) bars, RSI not computable,
       or a required value (close, high, flow, MA20, price) missing/NaN/<=0.
     - exclude: close < MA20 (disparity < 100.0)
     - exclude: disparity > 110.0, disparity = close / MA20 * 100
     - exclude: RSI > max_rsi
     - exclude: 5-day (foreign + institution) sum < 0 and at most 1 of those 5 days positive
  2. Score out of 100 (only for codes that cleared every cutoff):
     flow 35 + MA20 cross 25 + disparity 15 + headroom to prior high 15 + RSI 10
  3. Decision: score >= 75 pass, 55..74 watch, < 55 exclude.

--offline DIR reads one fixture per code: DIR/<code>.json or DIR/<code>.csv.
  JSON: {"code": "005930", "name": "...", "price": 71000, "bars": [{...}, ...]}
        or a bare list of bars. "price" is optional (defaults to the last close).
  CSV:  header row with date,close,high,foreign,institution
  Bar keys (aliases accepted): date/일자, close/종가, high/고가,
        foreign/foreign_net/외인순매수, institution/inst/institution_net/기관순매수.
  Bars are sorted by date when every bar has one; otherwise file order (oldest first) is used.

Not financial advice. This tool never places orders.
"""

import argparse
import csv
import json
import math
import os
import sys
from typing import Any, Dict, List, Optional, Sequence, Tuple

MA_WINDOW = 20
FLOW_RECENT = 5
CROSS_LOOKBACK = 3

DISPARITY_MIN = 100.0
DISPARITY_MAX = 110.0
PASS_SCORE = 75
WATCH_SCORE = 55

# comparisons are made on values rounded to this many places, so that e.g.
# 103.5 computed as 103.49999999999999 still lands in the 103.5 bucket
CMP_PLACES = 9
OUT_PLACES = 4

KEY_ALIASES = {
    "date": ("date", "일자", "dt"),
    "close": ("close", "종가"),
    "high": ("high", "고가"),
    "foreign": ("foreign", "foreign_net", "외인순매수", "외국인순매수"),
    "institution": ("institution", "inst", "institution_net", "기관순매수"),
}


class DataError(Exception):
    """A fixture cannot be read or is missing required values."""


# ---------------------------------------------------------------- parsing

def _num(v: Any) -> float:
    if v is None:
        return float("nan")
    if isinstance(v, bool):
        return float("nan")
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).strip().replace(",", "")
    if not s:
        return float("nan")
    try:
        return float(s)
    except ValueError:
        return float("nan")


def _pick(row: Dict[str, Any], field: str) -> Any:
    for k in KEY_ALIASES[field]:
        if k in row:
            return row[k]
    return None


def normalize_bars(rows: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    bars = []
    for r in rows:
        if not isinstance(r, dict):
            raise DataError("bar is not an object")
        d = _pick(r, "date")
        bars.append({
            "date": None if d is None else str(d),
            "close": _num(_pick(r, "close")),
            "high": _num(_pick(r, "high")),
            "foreign": _num(_pick(r, "foreign")),
            "institution": _num(_pick(r, "institution")),
        })
    if bars and all(b["date"] for b in bars):
        bars.sort(key=lambda b: b["date"])
    return bars


def load_fixture(offline_dir: str, code: str) -> Dict[str, Any]:
    """Return {"code", "name", "price", "bars"} for one code from DIR/<code>.json or .csv."""
    jpath = os.path.join(offline_dir, code + ".json")
    cpath = os.path.join(offline_dir, code + ".csv")
    if os.path.isfile(jpath):
        try:
            with open(jpath, encoding="utf-8") as fh:
                doc = json.load(fh)
        except (OSError, ValueError) as exc:
            raise DataError("cannot read %s: %s" % (os.path.basename(jpath), exc))
        if isinstance(doc, list):
            doc = {"bars": doc}
        if not isinstance(doc, dict) or not isinstance(doc.get("bars"), list):
            raise DataError("%s has no bars list" % os.path.basename(jpath))
        return {
            "code": str(doc.get("code", code)),
            "name": doc.get("name"),
            "price": doc.get("price"),
            "bars": normalize_bars(doc["bars"]),
        }
    if os.path.isfile(cpath):
        try:
            with open(cpath, encoding="utf-8-sig", newline="") as fh:
                rows = [dict((k.strip(), v) for k, v in r.items() if k is not None)
                        for r in csv.DictReader(fh)]
        except OSError as exc:
            raise DataError("cannot read %s: %s" % (os.path.basename(cpath), exc))
        return {"code": code, "name": None, "price": None, "bars": normalize_bars(rows)}
    raise DataError("no fixture %s.json or %s.csv" % (code, code))


# ---------------------------------------------------------------- indicators

def _finite_pos(v: Optional[float]) -> bool:
    return v is not None and isinstance(v, float) and math.isfinite(v) and v > 0


def _r(v: float, places: int = CMP_PLACES) -> float:
    return round(v, places)


def sma_at(values: Sequence[float], end: int, window: int = MA_WINDOW) -> Optional[float]:
    """Simple moving average of values[end-window+1 .. end]; None if not enough data."""
    if end < window - 1 or end >= len(values):
        return None
    chunk = values[end - window + 1:end + 1]
    return sum(chunk) / float(window)


def wilder_rsi(closes: Sequence[float], period: int = 14) -> Optional[float]:
    """Wilder RSI of the last close. None if fewer than period+1 closes.

    An average loss of 0 returns 100.0 (treated as overheated) instead of dividing by zero.
    """
    if period < 1 or len(closes) < period + 1:
        return None
    changes = [closes[i] - closes[i - 1] for i in range(1, len(closes))]
    gains = [c if c > 0 else 0.0 for c in changes]
    losses = [-c if c < 0 else 0.0 for c in changes]
    avg_gain = sum(gains[:period]) / float(period)
    avg_loss = sum(losses[:period]) / float(period)
    for i in range(period, len(changes)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / float(period)
        avg_loss = (avg_loss * (period - 1) + losses[i]) / float(period)
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - 100.0 / (1.0 + rs)


def ma20_crosses(closes: Sequence[float], lookback: int = CROSS_LOOKBACK) -> List[int]:
    """Indexes (within the last `lookback` bars) where close crossed up through MA20.

    A cross on day t means close[t-1] < MA20[t-1] and close[t] >= MA20[t].
    Days whose prior MA20 cannot be computed are not counted as crosses.
    """
    out = []
    n = len(closes)
    for t in range(max(1, n - lookback), n):
        prev_ma = sma_at(closes, t - 1)
        cur_ma = sma_at(closes, t)
        if prev_ma is None or cur_ma is None:
            continue
        if closes[t - 1] < prev_ma and closes[t] >= cur_ma:
            out.append(t)
    return out


# ---------------------------------------------------------------- scoring

def flow_stats(foreign: Sequence[float], inst: Sequence[float], days: int) -> Dict[str, Any]:
    f_days = list(foreign[-days:])
    i_days = list(inst[-days:])
    f5 = list(foreign[-FLOW_RECENT:])
    i5 = list(inst[-FLOW_RECENT:])
    combined5 = [f + i for f, i in zip(f5, i5)]
    return {
        "foreign_sum": sum(f_days),
        "institution_sum": sum(i_days),
        "combined_sum": sum(f_days) + sum(i_days),
        "recent5_sum": sum(combined5),
        "recent5_positive_days": sum(1 for c in combined5 if c > 0),
        "recent5_joint_buy_days": sum(1 for f, i in zip(f5, i5) if f > 0 and i > 0),
    }


def score_flow(stats: Dict[str, Any]) -> int:
    f_pos = stats["foreign_sum"] > 0
    i_pos = stats["institution_sum"] > 0
    pos5 = stats["recent5_positive_days"]
    joint5 = stats["recent5_joint_buy_days"]
    if f_pos and i_pos and pos5 >= 3 and joint5 >= 1:
        return 35
    if f_pos and i_pos and pos5 >= 2:
        return 25
    if (f_pos != i_pos) and pos5 >= 3:
        return 18
    if stats["combined_sum"] > 0 and pos5 <= 2:
        return 8
    return 0


def score_ma20_cross(close_today: float, ma20_today: float, cross_idx: Sequence[int], today_idx: int) -> int:
    if close_today < ma20_today:
        return 0
    if today_idx in cross_idx:
        return 25
    if cross_idx:
        return 20
    return 15


def score_disparity(disparity: float) -> int:
    d = _r(disparity)
    if DISPARITY_MIN <= d <= 103.5:
        return 15
    if 103.5 < d <= 106.0:
        return 10
    if 106.0 < d <= 108.5:
        return 4
    return 0


def score_headroom(headroom_pct: float) -> int:
    h = _r(headroom_pct)
    if h <= 0.0:
        return 15
    if h <= 2.5:
        return 12
    if h >= 6.0:
        return 10
    return 4


def score_rsi(rsi: float, max_rsi: float = 70.0) -> int:
    r = _r(rsi)
    if 50.0 <= r <= 62.0:
        return 10
    if 40.0 <= r < 50.0:
        return 7
    if 62.0 < r <= 70.0 and r <= _r(max_rsi):
        return 4
    return 0


def decide(score: int) -> str:
    if score >= PASS_SCORE:
        return "pass"
    if score >= WATCH_SCORE:
        return "watch"
    return "exclude"


# ---------------------------------------------------------------- evaluation

def _blank(code: str, days: int, rsi_period: int, max_rsi: float) -> Dict[str, Any]:
    return {
        "code": code,
        "name": None,
        "decision": "insufficient_data",
        "score": 0,
        "flow_score": 0,
        "ma20_cross_score": 0,
        "disparity_score": 0,
        "headroom_score": 0,
        "rsi_score": 0,
        "price": None,
        "close": None,
        "ma20": None,
        "disparity": None,
        "rsi": None,
        "prev_high": None,
        "headroom_pct": None,
        "flow": None,
        "cutoffs": [],
        "reasons": [],
        "days": days,
        "rsi_period": rsi_period,
        "max_rsi": max_rsi,
    }


def evaluate_bars(
    code: str,
    bars: Sequence[Dict[str, Any]],
    days: int = 20,
    rsi_period: int = 14,
    max_rsi: float = 70.0,
    price: Any = None,
    name: Optional[str] = None,
) -> Dict[str, Any]:
    """Apply the hard cutoffs, then the 100-point score, to oldest-first daily bars."""
    out = _blank(code, days, rsi_period, max_rsi)
    out["name"] = name

    def insufficient(reason: str) -> Dict[str, Any]:
        out["decision"] = "insufficient_data"
        out["score"] = 0
        out["cutoffs"].append("insufficient_data")
        out["reasons"].append(reason)
        return out

    if days < 1 or rsi_period < 1:
        return insufficient("days and rsi_period must be >= 1")
    need = max(days, rsi_period, MA_WINDOW)
    if len(bars) < need:
        return insufficient("need %d bars, have %d" % (need, len(bars)))

    closes = [b["close"] for b in bars]
    highs = [b["high"] for b in bars]
    foreign = [b["foreign"] for b in bars]
    inst = [b["institution"] for b in bars]
    for label, seq in (("close", closes), ("high", highs)):
        if not all(_finite_pos(v) for v in seq):
            return insufficient("%s missing, NaN or <= 0" % label)
    for label, seq in (("foreign", foreign), ("institution", inst)):
        if not all(isinstance(v, float) and math.isfinite(v) for v in seq):
            return insufficient("%s flow missing or NaN" % label)

    close = closes[-1]
    px = close if price is None else _num(price)
    if not _finite_pos(px):
        return insufficient("price missing, NaN or <= 0")
    ma20 = sma_at(closes, len(closes) - 1)
    if not _finite_pos(ma20):
        return insufficient("MA20 missing or <= 0")
    rsi = wilder_rsi(closes, rsi_period)
    if rsi is None or not math.isfinite(rsi):
        return insufficient("RSI(%d) needs %d closes" % (rsi_period, rsi_period + 1))

    disparity = close / ma20 * 100.0
    prior_highs = highs[-(days + 1):-1]
    prev_high = max(prior_highs) if prior_highs else None
    stats = flow_stats(foreign, inst, days)

    out.update({
        "price": px,
        "close": close,
        "ma20": round(ma20, OUT_PLACES),
        "disparity": round(disparity, OUT_PLACES),
        "rsi": round(rsi, OUT_PLACES),
        "prev_high": prev_high,
        "flow": stats,
    })
    if prev_high is None:
        return insufficient("no prior high")
    headroom = (prev_high - close) / close * 100.0
    out["headroom_pct"] = round(headroom, OUT_PLACES)

    # hard cutoffs, all reported
    d = _r(disparity)
    if d < DISPARITY_MIN:
        out["cutoffs"].append("below_ma20")
        out["reasons"].append("close below MA20 (disparity %.2f < 100.0)" % disparity)
    if d > DISPARITY_MAX:
        out["cutoffs"].append("overextended")
        out["reasons"].append("disparity %.2f > 110.0" % disparity)
    if _r(rsi) > _r(max_rsi):
        out["cutoffs"].append("rsi_overheated")
        out["reasons"].append("RSI %.2f > max %.2f" % (rsi, max_rsi))
    if stats["recent5_sum"] < 0 and stats["recent5_positive_days"] <= 1:
        out["cutoffs"].append("flow_exit")
        out["reasons"].append("5-day foreign+institution sum < 0 with %d positive day(s)"
                              % stats["recent5_positive_days"])
    if out["cutoffs"]:
        out["decision"] = "exclude"
        out["score"] = 0
        return out

    crosses = ma20_crosses(closes)
    parts = {
        "flow_score": score_flow(stats),
        "ma20_cross_score": score_ma20_cross(close, ma20, crosses, len(closes) - 1),
        "disparity_score": score_disparity(disparity),
        "headroom_score": score_headroom(headroom),
        "rsi_score": score_rsi(rsi, max_rsi),
    }
    out.update(parts)
    out["score"] = int(sum(parts.values()))
    out["decision"] = decide(out["score"])
    out["reasons"].append(
        "flow %d + ma20 %d + disparity %d + headroom %d + rsi %d = %d"
        % (parts["flow_score"], parts["ma20_cross_score"], parts["disparity_score"],
           parts["headroom_score"], parts["rsi_score"], out["score"]))
    return out


def evaluate_candidate(
    code: str,
    days: int = 20,
    rsi_period: int = 14,
    max_rsi: float = 70.0,
    offline_dir: Optional[str] = None,
) -> Dict[str, Any]:
    if offline_dir is None:
        out = _blank(code, days, rsi_period, max_rsi)
        out["cutoffs"].append("insufficient_data")
        out["reasons"].append("no data source: live fetch is not implemented, pass --offline DIR")
        return out
    try:
        doc = load_fixture(offline_dir, code)
    except DataError as exc:
        out = _blank(code, days, rsi_period, max_rsi)
        out["cutoffs"].append("insufficient_data")
        out["reasons"].append(str(exc))
        return out
    return evaluate_bars(code, doc["bars"], days, rsi_period, max_rsi,
                         price=doc.get("price"), name=doc.get("name"))


def sort_key(x: Dict[str, Any]) -> Tuple[int, int, int, float, str]:
    disp = x.get("disparity")
    disp_key = float("inf") if disp is None else float(disp)
    return (-int(x["score"]), -int(x["flow_score"]), -int(x["ma20_cross_score"]), disp_key, x["code"])


def select(
    codes: Sequence[str],
    days: int = 20,
    rsi_period: int = 14,
    max_rsi: float = 70.0,
    offline_dir: Optional[str] = None,
) -> Dict[str, Any]:
    items = [evaluate_candidate(c, days, rsi_period, max_rsi, offline_dir) for c in codes]
    items.sort(key=sort_key)
    return {"selected": [x["code"] for x in items if x["decision"] == "pass"], "candidates": items}


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Select KRX candidates using 20-day flow, MA20 cross, and RSI.")
    parser.add_argument("codes", nargs="+", help="Six-digit KRX stock codes")
    parser.add_argument("--days", type=int, default=20, help="Lookback trading days (default: 20)")
    parser.add_argument("--rsi-period", type=int, default=14, help="RSI lookback period (default: 14)")
    parser.add_argument("--max-rsi", type=float, default=70.0, help="Exclude RSI above this value (default: 70.0)")
    parser.add_argument("--offline", default=None, help="Offline fixture directory")
    parser.add_argument("--json", action="store_true", help="Output JSON")
    args = parser.parse_args(argv)

    res = select(args.codes, args.days, args.rsi_period, args.max_rsi, args.offline)

    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
    else:
        for x in res["candidates"]:
            print("%s: decision=%s score=%d reasons=%s"
                  % (x["code"], x["decision"], x["score"], "; ".join(x["reasons"])))
        print("selected: %s" % (",".join(res["selected"]) or "-"))
    return 0


if __name__ == "__main__":
    sys.exit(main())
