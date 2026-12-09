# CLAUDE.md - KRX Day Trader Agent Project Rules

## 1. Project Goal
- Port `Jakeschincariol/day-trader-skill` (11 US day-trading skills) to the South Korean stock market (KRX: KOSPI/KOSDAQ).
- Keep deterministic calculations in Python scripts and use Claude for orchestration, summaries, and explicit confirmation flows.

## 2. Core Engineering & Safety Rules
1. **Deterministic Math Only:** Never calculate tick sizes, position sizes, taxes, fees, or R-multiples mentally in LLM text; compute them in Python scripts.
2. **KRX Tick Compliance:** Snap entry, stop-loss, and take-profit prices to valid KRX tick increments.
3. **Round-Trip Costs:** Account for KRX securities transaction tax and brokerage fees when computing net R-multiples and position sizes.
4. **Paper Trading First:** Default broker execution to KIS virtual trading (`paper=true`). Never enable live orders without explicit double confirmation.
5. **Preserve Skill Guardrails:** Keep strict rules, negative constraints, and confirmation gates intact when adapting each `SKILL.md`.
6. **Regression Safety:** Run `python3 -m unittest discover -s tests` after changes and add offline fixture tests for KRX logic.

## 3. Secrets & Environment
- Load credentials strictly from `.env`. Never commit secrets or live account state.
