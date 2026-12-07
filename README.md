# LongTail Scout

**Solana long-tail token due-diligence agent — AI Agents track, Long Tail hackathon (CoinGecko API x Superteam Earn).**

Built Dec 2026 for the Long Tail hackathon. The Solana long tail moves fast
and most of it is noise: LongTail Scout fetches real market + onchain data,
scores each token 0–100, flags the risks, and shows its work — every figure
cites the endpoint it came from and the fetch timestamp.

## What it does

`python3 scout.py scan --query trending` pulls the trending Solana pools,
then for each token:

- **Scores 0–100**: momentum /25 (24h + 7d price change), liquidity depth /25
  (log scale, $10k → $1M), volume/liquidity ratio /20, volatility /15
  (computed from 24h hourly OHLCV), FDV / market-cap sanity /15.
- **Risk flags**: liquidity < $10k · 24h volatility > 80% · volume/liquidity
  < 0.05 · pool younger than 24h · no Solana pool data.
- **Prints a ranked table** and writes `report/report.json` + `report/report.html`
  (single static styled page, with Solana pool + mint addresses).

## Role of the CoinGecko API

CoinGecko data **drives the product** — there is no other price source:

- **CoinGecko public API v3** (`/coins/markets`, `/search/trending`,
  `/coins/{id}/market_chart?days=7`): prices, 24h change, volume, market cap,
  FDV, 7d charts for the `solana-ecosystem` category and ticker lookup.
- **GeckoTerminal** (CoinGecko's onchain API): Solana trending pools, pool
  reserves / volume / price change, and hourly OHLCV used for volatility.

All endpoints are public and need **no API key and no payment**. Calls are
rate-limit friendly (≥1s apart, retry on HTTP 429 with backoff). If a live
call fails, the scanner falls back to cached real-API fixtures and says so.

## How it uses Solana

- Candidates come from **GeckoTerminal Solana onchain pools**
  (`networks/solana/trending_pools`, pool + token + OHLCV endpoints) — real
  DEX liquidity, volume and pool age, not just CEX-style listings.
- Every pool address and token mint is **validated as a Solana base58
  address** (32 bytes → 43–44 base58 characters); invalid addresses are
  rejected and logged.
- Pool addresses and mints are shown in the report so any figure can be
  checked on-chain / on GeckoTerminal.

## Setup

Python 3.10+ only. **Standard library only — no pip dependencies, no install.**

```bash
git clone https://github.com/wx123ai/long-tail-agent.git
cd long-tail-agent
python3 --version   # 3.10+
```

## How to run

```bash
# Demo (offline, deterministic): real API responses captured 2026-12-07 in data/sample/
python3 scout.py scan --query trending --demo

# Live data (no key needed)
python3 scout.py scan --query trending --live
python3 scout.py scan --query solana-ecosystem --live   # long tail of the category (mcap < $50M)
python3 scout.py scan --query bonk --live               # single ticker

# View the report in a browser
python3 scout.py serve
# -> http://127.0.0.1:8000/report.html

# Tests (stdlib unittest, deterministic - run twice, same result)
python3 -m unittest discover -s tests
```

## Project layout

```
scout.py            # the whole agent: fetch, score, flag, report, serve
tests/test_scoring.py
data/sample/*.json  # real captured API responses (demo mode + live fallback)
report/             # generated report.json + report.html (after a scan)
demo.mp4            # demo video (<= 3 min)
SUBMISSION.md       # one-page submission summary
```

## Attribution

Data by CoinGecko API and GeckoTerminal (CoinGecko's onchain API).
This report is not investment advice. Do your own research.

## License

MIT. See [LICENSE](LICENSE).
