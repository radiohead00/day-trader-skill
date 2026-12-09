---
name: trader-news
description: >-
  News Monitor. Tracks breaking news on every stock you watch and flags what
  moves it: Yahoo Finance headlines per ticker, each company's 8-K filings on
  SEC EDGAR (earnings, CEO changes, deals, restatements, bankruptcy) and how
  far each stock is from yesterday's close. Shows only what is new since the
  last check, newest first, in New York time, tags each item (earnings,
  analyst, deal, halt, regulatory, macro...) and never repeats one. Use when
  the user says "any news on TSLA", "why is this moving", "what's the news on
  my watchlist", "morning briefing", "pre-market news", "monitor the news",
  "did anything break", "check the 8-Ks", or after /trader-scanner finds setups.
argument-hint: "[tickers]"
---

# trader-news

A chart can look perfect and still be about to gap on an earnings date, a
halt or a lawsuit. Before a setup becomes a trade, this skill reads the two
feeds that carry those first, for every stock on the watchlist, and tells you
only what is new. It also prints how far each stock has moved today, so a
headline and a move sit side by side.

Tool in this folder (standard library Python, no keys):

```bash
python3 "${CLAUDE_SKILL_DIR}/news.py"                         # watchlist + plan + portfolio
python3 "${CLAUDE_SKILL_DIR}/news.py" --tickers TSLA NVDA --hours 12
python3 "${CLAUDE_SKILL_DIR}/news.py" --no-sec --json
```

## What it reads and writes

| file / feed | what |
| --- | --- |
| `--tickers`, else `trader/watchlist.json` | the scanner's hits (trader-scanner) |
| `trader/plan.json` | the trade you are planning (trader-exit) |
| `trader/portfolio.json` | what you hold (trader-broker records fills there) |
| Yahoo Finance headline RSS | `https://feeds.finance.yahoo.com/rss/2.0/headline?s=TSLA&region=US&lang=en-US` |
| Yahoo Finance chart endpoint | the last price against yesterday's close (unofficial, can lag) |
| SEC EDGAR company Atom feed | 8-K by default (`--forms 8-K,10-Q` for more); needs `sec_user_agent` in `trader/config.json` or `SEC_USER_AGENT`, else filings are skipped with a note |
| `trader/state/news.json` | what has been shown (kept 30 days) and each ticker's CIK |

## The rules

- **Headlines are leads, not facts.** Before telling the user something
  happened, open the story or the filing and read it. Quote the source and
  link it. Never summarise a paywalled story you could not read: say so.
- **Filings beat headlines.** If an 8-K and a headline disagree, the 8-K is
  what the company told the SEC.
- **Say what it touches.** Every item lists the tickers it touches and its
  tags: earnings, analyst, legal, deal, capital, people, risk, halt,
  regulatory, macro. Filings marked `!` carry an important 8-K item: earnings
  results (2.02), an officer change (5.02), an impairment (2.06), a delisting
  notice (3.01), past financials no longer reliable (4.02), bankruptcy (1.03)
  or a cyber incident (1.05).
- **MOVING** marks a stock 3 % or more from yesterday's close (`--move-pct`).
  A move with no headline is worth saying out loud too.
- **No predictions.** Report what was published and how far the price is from
  yesterday's close. Never say what the stock will do next.

## Steps

1. Run the check: `python3 "${CLAUDE_SKILL_DIR}/news.py"`. Exit code 1 means
   nothing new. `--all` shows items already seen, `--json` gives everything
   machine readable, `--dry-run` leaves the state alone.
2. Read the items that matter: every `!` filing, anything tagged earnings,
   halt, legal, regulatory or risk, and every MOVING ticker first.
3. Write a short brief, per ticker: what happened, the source and link, the
   move, and one line on why it matters to the setup (for example "earnings
   are this week: an overnight gap can jump past any stop").
4. If a story changes the picture, say so before `/trader-entry` and
   `/trader-exit`: an earnings date inside the trade, a halt, an offering.
   Never act on a headline alone.

During the session: `/loop 15m /trader-news`, or a scheduled task each
morning before the open.

## Example: the reel

Monday 2026-10-19, TSLA broke its opening range at 10:15 AM ET. The check at
10:15 (Yahoo Finance's TSLA feed, 16 headlines since 8:00) leads with the
morning's real stories: "Meta and Musk earnings and September pending home
sales: What to Watch" (8:00, earnings), "Tesla-SpaceX Merger Mania Strikes
Wall Street Ahead of Earnings" (8:04, earnings, deal), "Tech Stock Rebound
Nudges US Equity Futures Mostly Higher Pre-Bell" (8:02, macro). The brief:
"Tesla reports this week, so the stock can gap overnight; today's trade is
in and out before the close. No new 8-K." At 10:52 the price line reads
`TSLA 366.48 +3.31% vs yesterday's close 354.72 at 10:52 ET  MOVING`. When a
ticker has no news, say so rather than padding the brief.

## What it never does

- Never invents or embellishes a story, a quote or a number.
- Never trades on news, and never tells the user to buy or sell because of a
  headline.
- Never hammers a server: one request per feed per ticker, a pause between
  calls, and SEC's 10 requests a second limit stays far away.

## KRX (KOSPI / KOSDAQ): OpenDART disclosures and Korean headlines

`krx_news.py` is the Korean News Monitor. In Korea the filing that moves a
stock is a DART disclosure (공시), so it leads; headlines come second.
`news.py` is unchanged.

```bash
python3 "${CLAUDE_SKILL_DIR}/krx_news.py"                              # KRX codes in watchlist + plan + portfolio
python3 "${CLAUDE_SKILL_DIR}/krx_news.py" --tickers 005930 035720 --days 3
python3 "${CLAUDE_SKILL_DIR}/krx_news.py" --tickers 005930 --all --json
python3 "${CLAUDE_SKILL_DIR}/krx_news.py" --no-headlines               # disclosures and moves only
```

1. **Disclosures (OpenDART `list.json`).** Every filing by the company or
   the exchange in the last `--days` days (default 3). The six-digit code is
   mapped to DART's eight-digit `corp_code` through `corpCode.xml` (cached 7
   days), with the same client as `/trader-analyst` and `/trader-pelosi`
   (`trader-analyst/dart.py`). Key: `DART_API_KEY`, else `OPENDART_API_KEY`,
   from `.env`. The key is never printed: every URL and error has it masked.
   With no key, disclosures are skipped with a note and headlines still run.
2. **Each filing is classified by its report name.** Marked `!` (read it
   before any trade): 단일판매·공급계약 (single sales or supply contract) and
   its 해지 (cancellation), 유상증자 (rights offering), 전환사채 (CB) and
   신주인수권부사채 (BW), 감자 (capital reduction), 최대주주변경 (change of the
   largest shareholder), 거래정지 (trading halt) and 거래재개, 불성실공시법인
   (unfaithful disclosure, also its 예고 notice), 관리종목 and 상장폐지 review,
   조회공시 (the exchange asking about a rumour), 투자경고·위험, 횡령·배임,
   회생·부도, and 잠정실적 (preliminary results). Tagged but not marked:
   무상증자, EB, 리픽싱 (conversion price reset), conversions, mergers and
   splits, buybacks, dividends, insider and 5 % reports (`/trader-pelosi`
   reads those), periodic reports, IR. `[기재정정]` means a correction:
   compare it with the original. A filing by 유가증권시장본부 or 코스닥시장본부
   is the exchange acting on the stock.
3. **Dilution is computed, never guessed.** For 유상증자, CB and BW the
   structured APIs (`piicDecsn.json`, `cvbdIsDecsn.json`, `bdwtIsDecsn.json`)
   give the new shares and the share count; the script works out the
   dilution percent (Decimal, half up) and prints the conversion or
   exercise price and the first date the bonds can turn into shares. Quote
   those numbers; never redo them in the brief. `--no-details` skips them.
4. **Headlines** come from Google News in Korean, searched by the company's
   DART name, tagged by Korean keywords (실적, 목표주가, 수주, 유상증자, CB,
   거래정지, VI, 금리...). A headline naming another watched company counts
   for it too; one story with two links shows once.
5. **The move.** Yahoo's chart for `005930.KS` / `035720.KQ` in whole won
   against yesterday's close: MOVING at 3 % (`--move-pct`), NEAR UPPER or
   LOWER LIMIT at 28 % or more (the daily limit is +-30 %). The exchange
   comes from the scanner's watchlist, the `.KS` / `.KQ` suffix, DART's
   `corp_cls`, or `--exchange`.
6. **Times are Seoul (KST).** OpenDART gives the filing date, not the time:
   say "filed on 2026-12-09", never a time. State goes to
   `trader/state/krx-news.json` (30 days), so an item shows once. Exit code
   1 means nothing new.

The rules above still hold: filings beat headlines, every item is read
before it is reported, and nothing here predicts the next move. A halt, an
unfaithful-disclosure notice or a fresh CB inside the trade is a reason to
say so before `/trader-entry` and `/trader-exit`, never a reason to trade.

## Safety

Education and tooling, not financial advice. This skill only reads and
reports. Nothing places an order except `/trader-broker`, after
`/trader-risk` passes and the user types an explicit yes for that order.
