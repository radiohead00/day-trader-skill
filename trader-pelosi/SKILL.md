---
name: trader-pelosi
description: >-
  The Pelosi Tracker. Watches the stock trades members of Congress must
  disclose under the STOCK Act: reads the House Clerk's public Periodic
  Transaction Reports (PTRs) as soon as they are posted, alerts once per new
  filing, and turns each PDF into clean rows (who, owner, stock, ticker,
  buy or sell, options strike and expiry, trade date, amount range, how many
  days it took to disclose). Flags trades in stocks you hold. Senate reports
  are covered by a documented manual route. Use when the user says "what is
  Pelosi buying", "track Nancy Pelosi", "Congress trades", "politician stock
  trades", "did any congressman buy X", "alert me when Pelosi files", or
  "run the Pelosi skill". For KOSPI / KOSDAQ stocks it tracks foreign and
  institutional net buying (streaks, surges) and OpenDART executive, major
  holder and 5 % reports: "외국인 순매수", "기관 수급", "임원 지분 변동",
  "대량보유 공시".
argument-hint: "[member name] [--read]"
---

# trader-pelosi

Members of Congress have to report their trades, their spouse's and their
dependent children's. The House Clerk posts every report as a PDF and lists
them all in one index file per year. This skill reads that index, notices the
moment a new report appears, and reads the report for you.

It is fast. It is not early. A PTR is due within 30 days of the member
learning of the trade and never more than 45 days after it, so by the time
anyone can read it the trade is days or weeks old. There is no inside
information here: only public filings, read quickly. Say that every time.

Tool in this folder (standard library Python; `pdftotext` from poppler is
optional, to read the PDFs locally):

```bash
python3 "${CLAUDE_SKILL_DIR}/ptr.py" --help
```

## What it reads and writes

- Reads `https://disclosures-clerk.house.gov/public_disc/financial-pdfs/<YEAR>FD.zip`
  (one `<Member>` per filing: name, district, FilingType, FilingDate, DocID)
  and each PTR at `.../public_disc/ptr-pdfs/<YEAR>/<DocID>.pdf`.
- Writes `trader/state/pelosi.json` (the DocIDs already shown, so each PTR
  alerts once) and keeps downloaded PDFs in `trader/state/ptr-pdfs/`.
- Reads `trader/portfolio.json` (if it exists) to flag trades in what you hold.

## The rules

- **Quote the filing, not a tracker.** Every row comes from the PTR PDF on the
  Clerk's site, with its DocID and link. Third-party trackers are fine for
  browsing but can be off (Capitol Trades showed Pelosi's trade dates one day
  earlier than her PTRs). The PTR wins.
- **Amounts are ranges.** "$1,000,001 - $5,000,000", never "$3 million".
- **Owner matters.** SP is the spouse, JT joint, DC a dependent child, blank
  the member. Pelosi's 2026 trades are all SP: Paul Pelosi.
- **Say the delay.** Each row shows how many days passed between the trade
  and the filing; over 45 is flagged as late.
- **Options are options.** A call bought with a strike and an expiry is not
  a share purchase. The tool reads contracts, strike and expiry from the
  description and marks exercises.

## Step 1: what has been filed

```bash
python3 "${CLAUDE_SKILL_DIR}/ptr.py" index --member pelosi
python3 "${CLAUDE_SKILL_DIR}/ptr.py" index --since 2026-10-01        # every member
python3 "${CLAUDE_SKILL_DIR}/ptr.py" index --member "Josh Gottheimer" --year 2025
```

`--member` takes a last name, "First Last" or "Last, First", and repeats.
`--type ''` lists every filing type (annual reports are type O).

## Step 2: watch for new ones

```bash
python3 "${CLAUDE_SKILL_DIR}/ptr.py" new --member pelosi --read
```

Shows only PTRs not seen at the last check (the first run shows the last 45
days), downloads and reads them with `--read`, and records them in the state
file. Exit code 1 means nothing new. In January it also checks last year's
index. The Clerk rebuilds the index file about once a day (the copy read on
2026-10-13 was stamped 09:00 that morning), so checking every hour on weekdays
is plenty: run it with `/loop 1h` or a scheduled task.

## Step 3: read a report

```bash
python3 "${CLAUDE_SKILL_DIR}/ptr.py" fetch 20035143
python3 "${CLAUDE_SKILL_DIR}/ptr.py" parse ptr.txt --filed 2026-08-21 --json
```

`fetch` saves the PDF and, if `pdftotext` is installed, prints the rows. If it
is not installed, open the saved PDF and read it directly: you can read PDFs.
`parse` turns `pdftotext -layout` text into rows. Check the row count against
the PDF when a report runs over several pages.

## Example: a real alert

```
NEW Periodic Transaction Report: Hon. Nancy Pelosi (CA11) filed 2026-08-21, doc 20035143
  - spouse purchase, Bloom Energy Corporation Class A Common Stock (BE): 100 call
    options, $100 strike, expires 2027-06-17, $1,000,001 - $5,000,000, traded
    2026-07-24, disclosed 28 days later
```

The same PTR also shows 10,000 and 5,000 BE shares, a second block of 100 BE
calls on 07/28, Intel shares and 50 Intel calls ($50 strike, 6/17/27), and a
private real estate LLC with no ticker. Her other 2026 PTRs: 20033725
(01/23), 20034836 (06/23, Intel and Uber calls) and 20035553 (10/02, a real
estate LLC). Then: "This is a public disclosure filed 28 days after the trade.
It says what Paul Pelosi bought in July, not what anyone will buy next."

If the user wants to act on it, it goes the long way: a disclosure is weeks
old, so it is a reason to look at a chart, not a setup. `/trader-scanner`
and `/trader-entry` decide if there is a trade today; then shares only (the
config has `allow_options: false`), sized by `/trader-budget`, checked by
`/trader-risk`, placed by `/trader-broker` only after their yes.

## The Senate: the manual route

Senate reports live at `https://efdsearch.senate.gov`. Before searching, the
site asks you to tick a box agreeing to the legal limits on how the reports
may be used. That is an agreement for the person to accept, so this skill
does not click it or automate it. The route:

1. The user opens `https://efdsearch.senate.gov/search/` in their browser and
   accepts the agreement themselves.
2. They pick the report type "Periodic Transactions", type the senator's last
   name, set the date range and search.
3. They open the report: electronic filings show a table of transactions,
   paper filings are scanned images.
4. They paste the table (or a screenshot, or the saved page) into the chat,
   and you write it up in the same shape as the House rows, with the report
   link, and the same 45-day caveat.

## What it never does

- Never says or implies a member has inside information, or that copying a
  politician beats the market. No return claims.
- Never presents a range as an exact dollar figure or a tracker's date as the
  trade date.
- Never places an order, and never copies options trades.
- Never automates the Senate agreement or any login.

## KRX (KOSPI / KOSDAQ): insiders and big money

Korea has no STOCK Act filings to read, so the KRX side of this skill tracks
the two public signals closest to it: what foreigners and institutions bought
and sold yesterday, and what executives, major holders and 5 % holders
reported to DART. The folder keeps its name.

```bash
python3 "${CLAUDE_SKILL_DIR}/krx_flow.py" flow 005930 000660
python3 "${CLAUDE_SKILL_DIR}/krx_flow.py" insiders 005930 --since 2026-11-01
python3 "${CLAUDE_SKILL_DIR}/krx_flow.py" insiders 005930 --new      # alerts once per report
```

- **flow** reads KIS Open API investor flow (투자자별 매매동향, the last 30
  sessions) with `KIS_APP_KEY` and `KIS_APP_SECRET` from `.env`
  (`KIS_IS_PAPER=true`, the default, uses the virtual trading server; reading
  flow places nothing). For foreigners (외국인) and institutions (기관계) it
  shows the net amount (million won) and shares, the streak of net buying or
  selling sessions, the 5 and 20 session totals, and a BUY SURGE or SELL SURGE
  when the latest session is 3 times (`--surge`) the average size of the 20
  (`--window`) before it. Both buying on the same day is called out (쌍끌이).
  Today's flow is final only after the close.
- **insiders** reads OpenDART (`DART_API_KEY`, else `OPENDART_API_KEY`):
  `elestock.json` (임원·주요주주 특정증권등 소유상황보고서) and `majorstock.json`
  (5 % 대량보유상황보고서). Each row: who and their role, BUY (holding up) or
  SELL (holding down), the change in shares, the holding after it, the report
  date and the DART link. `--new` remembers what it showed in
  `trader/state/krx-insiders.json` (the first run shows the last 30 days).
- **Say the delay, every time.** An executive or major-holder report is due
  within 5 business days of the change; a 5 % report within 5 business days,
  or for the short form by the 10th of the next month. OpenDART gives the
  report date, not the trade date: say "reported on", never "bought on".
- **A rise is not a purchase.** Grants, conversions, gifts and inheritance
  raise a holding too. Open the filing for the reason before calling it a buy.
- **Flow is not a signal by itself.** Foreign and institutional buying is
  public and already in the price by the time anyone reads it.

If the user wants to act on any of it, the same long way: `/trader-scanner`
and `/trader-entry` decide whether there is a trade today, `/trader-budget`
sizes it, `/trader-risk` checks it, and `/trader-broker` places it only after
the user types yes for that exact order.

## Safety

- Education and tooling, not financial advice. Nothing in this pack is a
  recommendation to buy or sell anything.
- Paper trading by default (`"paper": true` in `trader/config.json`).
- Nothing places an order except `/trader-broker`, and only after
  `/trader-risk` passes AND the user types an explicit yes for that order in
  the chat, AND the brokerage tool is set to "Needs approval" in Claude
  (Customize > Connectors > tool permissions) so Claude's own "Allow once /
  Deny" card appears too. Never "Always allow" an order tool.
- No options, margin, shorting or leverage unless the config allows it and
  the user confirms.
- Congressional trades are PUBLIC disclosures filed up to 45 days after the
  trade (STOCK Act). This skill reads them fast; it has no inside
  information, and it says so.
- KRX insider and 5 % reports are PUBLIC disclosures filed days after the
  change (공시 지연), and investor flow is yesterday's. Not inside information,
  not investment advice (투자 조언이 아닙니다).
