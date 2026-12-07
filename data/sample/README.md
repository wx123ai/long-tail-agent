# Fixtures - real API responses, captured 2026-12-07 ~16:28 UTC

These files are **verbatim responses from the live public APIs** (no API key),
captured once so `--demo` mode works offline and deterministically. They are
not invented numbers: every figure in a demo report can be traced back to
one of these files, and each file's source endpoint is recorded in
`report.json` provenance.

| File | Endpoint |
|---|---|
| `geckoterminal_trending_pools.json` | `GET /api/v2/networks/solana/trending_pools` |
| `geckoterminal_pool_blip.json` | `GET /api/v2/networks/solana/pools/2SsqUyn6b56CVFYPuntD7Yjz9XMZVVjEq6CFySjof46c` |
| `geckoterminal_pool_blip_ohlcv_24h.json` | `GET /api/v2/networks/solana/pools/{pool}/ohlcv/hour?aggregate=1&limit=24` |
| `geckoterminal_token_blip.json` | `GET /api/v2/networks/solana/tokens/2V1VcRwbu9qpdfApnZ8iMwX8dTjZJK8eRy55jR5Upump` |
| `coingecko_markets_solana_ecosystem.json` | `GET /api/v3/coins/markets?vs_currency=usd&category=solana-ecosystem&order=market_cap_desc&per_page=20&page=1` |
| `coingecko_markets_solana_ecosystem_p2.json` | same, `per_page=100&page=2` (ranks 101-200, where the sub-$50M long tail lives) |
| `coingecko_trending.json` | `GET /api/v3/search/trending` |
| `coingecko_market_chart_solana_7d.json` | `GET /api/v3/coins/solana/market_chart?vs_currency=usd&days=7` |

Demo mode only has an OHLCV fixture for the Blip pool, so only that token
gets a computed 24h volatility in demo; live mode fetches OHLCV for the
top 5 pools.
