---
name: trader-analyst
description: >-
  The Earnings Analyst. Reads a company's reported numbers straight from SEC
  EDGAR (XBRL company facts from its 10-Qs and 10-Ks, plus the latest earnings
  8-K and its press release) and sums up what changed: revenue, gross,
  operating and net margins, net income and diluted EPS, quarter by quarter,
  each against the same quarter a year earlier, with the trailing twelve
  months. Reads an earnings call transcript when you paste one. Use when the
  user says "how did Tesla's earnings look", "analyze the earnings", "what
  changed this quarter", "is revenue growing", "check the 10-Q", "compare
  margins", "sum up the call", "does it report this week", or before trading
  a stock around its earnings. For KOSPI / KOSDAQ companies it reads
  OpenDART periodic reports (consolidated first, separate as fallback) with
  YoY, QoQ and a derived fourth quarter: "삼성전자 실적", "분기 실적 분석".
argument-hint: "[tickers]"
---

# trader-analyst

Earnings move stocks more than anything else on the calendar, and the press
release is written to put the best number first. This skill reads the numbers
the company actually filed with the SEC, lines them up quarter by quarter, and
says plainly what changed. For a day trader it answers two questions before a
trade: what did the last report say, and is the next one inside this trade?

Tool in this folder (standard library Python, no keys):

```bash
python3 "${CLAUDE_SKILL_DIR}/facts.py" --help
```

It needs the SEC User-Agent (`sec_user_agent` in `trader/config.json`, or
`SEC_USER_AGENT`): "Your Name you@example.com" with the user's real name and
email. It refuses to call SEC without one.

## What it reads and writes

- Reads `https://data.sec.gov/api/xbrl/companyfacts/CIK##########.json` (every
  number the company has tagged in its filings), the company's submissions
  list (for the newest 10-Q or 10-K and the newest 8-K with item 2.02,
  "Results of Operations") and that 8-K's folder to find the press release
  (the EX-99.1 exhibit).
- Writes `trader/metrics.json` with `--metrics`: one row per company (TTM
  revenue, net income and diluted EPS, the latest margins and growth), for
  your notes or a spreadsheet. `metrics.example.json` in this folder is a
  real run for AAPL, AXP, GOOGL, KO and BAC on 2026-10-13.
- Earnings calls: the tool does not fetch transcripts. If the user pastes one
  (or the company's IR page has it), read it and sum up what management said
  changed: guidance, margins, demand, anything they declined to answer.
- The next report date is not in SEC data. Look for it in `/trader-news`
  headlines or on the company's investor relations page, and say where it
  came from.

## The rules

- **Filed numbers first.** The table comes from XBRL facts the company filed.
  Use the press release for context (guidance, segment colour), and say which
  numbers came from where.
- **Compare like with like.** Growth is against the same quarter a year
  earlier. Quarter-on-quarter changes are shown but many businesses are
  seasonal (Apple's December quarter is always its biggest).
- **Say what is derived.** Companies do not file a Q4 10-Q. The fourth
  quarter is the 10-K year minus the three quarters inside it and is marked
  "derived"; derived EPS is approximate.
- **Say when the data lags.** SEC's facts API can trail a filing. When the
  newest 10-Q is later than the newest quarter in the facts, the tool prints a
  NOTE with the link: read the 10-Q itself before summarising.
- **Flag one-offs.** When net income is above operating income, gains outside
  the business (investment marks, tax items) are inside it. The tool says so.
  Banks and insurers have no gross margin: blank, not zero.

## Steps

1. Run it for the companies in question (or the tickers on
   `trader/watchlist.json`):

   ```bash
   python3 "${CLAUDE_SKILL_DIR}/facts.py" TSLA
   python3 "${CLAUDE_SKILL_DIR}/facts.py" TSLA NVDA AMD --metrics trader/metrics.json
   ```

   `--quarters 8` shows two years, `--json` everything machine-readable,
   `--cik` a company without a ticker.
2. Open the latest earnings press release (the EX-99 link) and the 10-Q when
   the numbers need context, and read them.
3. Write the summary: one line on the quarter (revenue, EPS, growth), one on
   margins, one on anything unusual (a one-off, a derived quarter, data that
   lags), and the links. Plain words, real numbers, no adjectives the numbers
   do not support.
4. If the next report falls inside the planned trade (an overnight hold, or a
   report before the open), say it before `/trader-exit` sets the stop: a stop
   does not protect against a gap, the stock can open past it.

## Example: the reel's stock

`facts.py TSLA` (run 2026-10-20): quarter ending 2026-06-30 (Q2 2026),
revenue $28.24B, +25.5% against a year earlier, net income $1.11B (-4.9%),
diluted EPS $0.32 (-3.0%); gross margin 16.8% (-4.3 points on the quarter
before), operating margin 1.4%; last four quarters $103.6B revenue and $1.08
EPS. The tool flags that net income is above operating income, so gains
outside the business are inside it. Latest 10-Q filed 2026-07-23. Monday's
headlines said Tesla reports this week, so the summary ends: "The next report
is days away. A day trade that closes before the bell is not exposed to it;
anything held overnight is."

`facts.py AAPL` (2026-10-13): revenue $109.42B, +16.4% against a year
earlier, diluted EPS $2.02 (+28.7%). For Coca-Cola the tool noted that SEC's
facts stopped at 2026-04-03 while the 10-Q for 2026-07-03 was already filed,
so the summary read that 10-Q directly.

## What it never does

- Never says a stock is cheap, expensive, a buy or a sell. It reports what
  the company filed.
- Never invents a number the filings do not have, or estimates a quarter it
  cannot derive.
- Never calls SEC without the User-Agent, and stays well under 10 requests a
  second.

## KRX (KOSPI / KOSDAQ): OpenDART

Korean companies file with the FSS, not the SEC. `krx_facts.py` reads their
periodic reports from OpenDART; `dart.py` next to it is the shared client
(trader-pelosi uses it too).

```bash
python3 "${CLAUDE_SKILL_DIR}/krx_facts.py" 005930
python3 "${CLAUDE_SKILL_DIR}/krx_facts.py" 005930 000660 --quarters 8 --years 3 --json
```

- **The key.** `DART_API_KEY` in `.env`, else `OPENDART_API_KEY` (a free key
  from opendart.fss.or.kr). It refuses to call without one, never prints the
  key, and takes `crtfc_key` out of every URL it shows. Never ask the user to
  paste the key into the chat.
- **Six digits to eight.** OpenDART names a company by its 8-digit corp_code.
  `corpCode.xml` maps the 6-digit KRX code (005930) to it (00126380); the
  file is cached in `trader/state/dart-corpcode.zip` for 7 days.
- **Which reports.** `list.json` with `pblntf_ty=A` (periodic reports, final
  versions only), then `fnlttSinglAcntAll.json` for each one: reprt_code
  11013 (Q1), 11012 (half year), 11014 (Q3), 11011 (annual).
- **Consolidated first.** CFS (연결) is read first; a company without
  subsidiaries has only OFS (별도), and the tool falls back to it and says so.
  Growth between a CFS quarter and an OFS quarter is left blank: never compare
  them. `--fs OFS` reads the separate statements only.
- **The fourth quarter is derived.** No Q4 report exists: Q4 = the annual
  report's year minus the Q3 report's nine-month cumulative, marked
  "derived". Derived EPS is approximate.
- **Growth.** Revenue, operating income, net income and basic EPS, YoY (same
  quarter a year earlier) and QoQ, in Python, rounded half up to 0.1 %. A
  change of sign is a label, not a percentage: turned to profit (흑자전환),
  turned to loss (적자전환), loss continued (적자지속). Amounts print in 억 won
  (100 million won), EPS in won.
- **What it does not read.** Preliminary results (영업(잠정)실적, a fair
  disclosure) usually come weeks before the quarterly report. The quarterly
  report is due 45 days after the quarter, the annual one 90 days after the
  year. If a preliminary release is newer than the last report, say so and
  read it on dart.fss.or.kr; do not mix its numbers into the table.
- A December fiscal year is assumed (almost every KRX company); for another
  year end the tool prints a NOTE.

Report the same way as for US stocks: one line on the quarter, one on margins,
one on anything unusual (a derived Q4, a fallback to OFS, a turn to loss), and
the DART link. Filed numbers only: never call a stock cheap or a buy.

## Safety

Education and tooling, not financial advice. This skill only reads filings.
Nothing places an order except `/trader-broker`, after `/trader-risk` passes
and the user types an explicit yes for that order.
