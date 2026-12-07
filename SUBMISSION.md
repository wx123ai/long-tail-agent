# SUBMISSION — LongTail Scout

- **Project name:** LongTail Scout
- **Track:** AI Agents
- **Hackathon:** Long Tail — CoinGecko API x Superteam Earn (build window Dec 1–15, 2026)
- **Repo:** https://github.com/wx123ai/long-tail-agent
- **Demo video:** `demo.mp4` in the repo root (≤ 3 min)
- **Team:** wx123ai

## What it does

LongTail Scout is a Solana long-tail token due-diligence agent (Python 3.10+,
stdlib only, no pip deps, no API key). One command scans trending Solana
tokens, scores each 0–100 on momentum, liquidity depth, volume/liquidity
ratio, 24h volatility (from hourly OHLCV) and FDV/market-cap sanity, applies
risk flags (liquidity < $10k, volatility > 80%, volume/liquidity < 0.05,
pool < 24h old), prints a ranked table, and writes `report.json` +
`report.html`. Every figure cites its source endpoint + fetch timestamp.

## Role of the CoinGecko API

CoinGecko data drives the product: CoinGecko API v3 (`/coins/markets`,
`/search/trending`, `/coins/{id}/market_chart`) supplies prices, 24h/7d
changes, volume, market cap and FDV; GeckoTerminal (CoinGecko's onchain API)
supplies Solana trending pools, pool reserves/volume and hourly OHLCV.
All public no-key endpoints; rate-limit aware with 429 backoff and a
fixture fallback that is clearly labelled.

## How it uses Solana

Candidates are real Solana DEX pools from GeckoTerminal (`networks/solana/...`),
pool + mint addresses are validated as Solana base58 (32 bytes, 43–44 chars)
and shown in the report for onchain verification. Volatility and pool age
come from onchain pool data.

## How to run (judge path)

```bash
git clone https://github.com/wx123ai/long-tail-agent.git
cd long-tail-agent
python3 scout.py scan --query trending --demo   # offline, real captured data
python3 scout.py scan --query trending --live   # fresh data, no key needed
python3 scout.py serve                          # http://127.0.0.1:8000/report.html
python3 -m unittest discover -s tests           # 13 tests, deterministic
```

Built Dec 2026 for the Long Tail hackathon. Data by CoinGecko API.
Not investment advice.
