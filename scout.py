#!/usr/bin/env python3
"""LongTail Scout - a Solana long-tail token due-diligence agent.

Built Dec 2026 for the Long Tail hackathon (CoinGecko API x Superteam Earn).

Data sources (public, no API key, no payment):
  * CoinGecko public API v3 - market data, trending, 7d charts
      https://api.coingecko.com/api/v3/coins/markets?vs_currency=usd&category=solana-ecosystem
      https://api.coingecko.com/api/v3/search/trending
      https://api.coingecko.com/api/v3/coins/{id}/market_chart?vs_currency=usd&days=7
  * GeckoTerminal (CoinGecko's onchain API, no key) - Solana pools / tokens
      https://api.geckoterminal.com/api/v2/networks/solana/trending_pools
      https://api.geckoterminal.com/api/v2/networks/solana/tokens/{address}
      https://api.geckoterminal.com/api/v2/networks/solana/pools/{address}
      https://api.geckoterminal.com/api/v2/networks/solana/pools/{address}/ohlcv/hour?aggregate=1&limit=24

Python 3.10+ standard library only. No pip dependencies, no API keys.

Usage:
    python3 scout.py scan --query trending [--live | --demo]
    python3 scout.py scan --query solana-ecosystem [--live | --demo]
    python3 scout.py scan --query bonk [--live | --demo]
    python3 scout.py serve [--port 8000]

Every figure in the output cites the endpoint it came from plus the fetch
timestamp (provenance). If live calls fail, the scanner falls back to the
cached real-API fixtures in data/sample/ and says so loudly.
"""

from __future__ import annotations

import argparse
import datetime
import html as html_mod
import json
import math
import os
import sys
import time
import urllib.error
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = "1.0.0"
BASE_DIR = Path(__file__).resolve().parent
SAMPLE_DIR = BASE_DIR / "data" / "sample"
DEFAULT_OUT = BASE_DIR / "report"

CG_BASE = "https://api.coingecko.com/api/v3"
GT_BASE = "https://api.geckoterminal.com/api/v2"

CG_MARKETS_URL = (
    CG_BASE + "/coins/markets?vs_currency=usd&category={category}"
    "&order=market_cap_desc&per_page={per_page}&page={page}"
)
CG_TRENDING_URL = CG_BASE + "/search/trending"
CG_CHART_URL = CG_BASE + "/coins/{coin_id}/market_chart?vs_currency=usd&days=7"
GT_TRENDING_URL = GT_BASE + "/networks/solana/trending_pools"
GT_POOL_URL = GT_BASE + "/networks/solana/pools/{address}"
GT_TOKEN_URL = GT_BASE + "/networks/solana/tokens/{address}"
GT_OHLCV_URL = (
    GT_BASE + "/networks/solana/pools/{address}/ohlcv/hour?aggregate=1&limit=24"
)

BASE58_ALPHABET = set("123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz")

# Risk thresholds (documented, so a judge can audit them).
LIQ_MIN_USD = 10_000          # flag: liquidity below $10k
VOLATILITY_MAX_PCT = 80.0      # flag: 24h volatility above 80%
VOL_LIQ_MIN = 0.05             # flag: 24h volume / liquidity below 0.05
POOL_MIN_AGE_HOURS = 24        # flag: pool younger than 24h
LONG_TAIL_MCAP_MAX_USD = 50_000_000  # "long tail" = market cap below $50M


def utcnow_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="seconds")


def clamp(x: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, x))


def is_valid_solana_address(addr) -> bool:
    """A Solana mint / pool address: 32 bytes encoded as base58.

    32 bytes encode to 43 or 44 base58 characters (leading zero bytes shorten
    it), so both lengths are valid. Rejects anything else (wrong length,
    0/O/I/l characters, non-base58).
    """
    if not isinstance(addr, str) or len(addr) not in (43, 44):
        return False
    return all(c in BASE58_ALPHABET for c in addr)


# ---------------------------------------------------------------- scoring
# Pure, deterministic functions: same inputs -> same score, every time.
# Components sum to 100.

def score_momentum(chg_24h, chg_7d=None) -> float:
    """0-25. +50% (24h) maps to 25, -50% maps to 0; 7d nudges +/-2."""
    if chg_24h is None:
        return 12.5
    s = clamp((chg_24h + 50.0) / 100.0, 0.0, 1.0) * 25.0
    if chg_7d is not None:
        s = clamp(s + clamp(chg_7d, -20.0, 20.0) * 0.1, 0.0, 25.0)
    return round(s, 2)


def score_liquidity(liquidity_usd) -> float:
    """0-25, log scale: $10k -> 0, $100k -> 12.5, $1M -> 25."""
    if liquidity_usd is None or liquidity_usd <= 0:
        return 0.0
    return round(clamp(math.log10(liquidity_usd / 10_000.0) / 2.0, 0.0, 1.0) * 25.0, 2)


def score_volume_ratio(volume_24h, liquidity_usd) -> float:
    """0-20. Healthy turnover is 0.05x-2x of liquidity per day."""
    if not volume_24h or not liquidity_usd or liquidity_usd <= 0:
        return 0.0
    r = volume_24h / liquidity_usd
    if 0.05 <= r <= 2.0:
        return 20.0
    if r < 0.05:
        return round(20.0 * (r / 0.05), 2)
    return round(max(0.0, 20.0 - (r - 2.0) * 2.0), 2)


def volatility_from_ohlcv(ohlcv_list):
    """24h volatility % from hourly OHLCV rows [ts, open, high, low, close, vol].

    (max high - min low) / mean close * 100. Returns None if unusable.
    """
    if not ohlcv_list or len(ohlcv_list) < 2:
        return None
    try:
        highs = [float(r[2]) for r in ohlcv_list]
        lows = [float(r[3]) for r in ohlcv_list]
        closes = [float(r[4]) for r in ohlcv_list]
    except (TypeError, ValueError, IndexError):
        return None
    mean_close = sum(closes) / len(closes)
    if mean_close <= 0:
        return None
    return round((max(highs) - min(lows)) / mean_close * 100.0, 2)


def score_volatility(vol_pct) -> float:
    """0-15. <20% vol -> 15, >80% vol -> 0, linear between. No data -> 7.5."""
    if vol_pct is None:
        return 7.5
    return round(clamp((VOLATILITY_MAX_PCT - vol_pct) / (VOLATILITY_MAX_PCT - 20.0), 0.0, 1.0) * 15.0, 2)


def score_fdv_sanity(fdv, market_cap) -> float:
    """0-15. FDV/market-cap near 1-3x is sane; >10x or <1x is not.

    No FDV data -> neutral 7.5 (never invent a number).
    """
    if not fdv or not market_cap or market_cap <= 0:
        return 7.5
    ratio = fdv / market_cap
    if 1.0 <= ratio <= 3.0:
        return 15.0
    if ratio < 1.0:
        return round(15.0 * ratio, 2)
    return round(max(0.0, 15.0 - (ratio - 3.0) * 2.0), 2)


def score_token(cand: dict) -> dict:
    """Score one candidate dict. Returns {total, breakdown{...}}."""
    b = {
        "momentum": score_momentum(cand.get("change_24h_pct"), cand.get("change_7d_pct")),
        "liquidity": score_liquidity(cand.get("liquidity_usd")),
        "volume_ratio": score_volume_ratio(cand.get("volume_24h_usd"), cand.get("liquidity_usd")),
        "volatility": score_volatility(cand.get("volatility_24h_pct")),
        "fdv_sanity": score_fdv_sanity(cand.get("fdv_usd"), cand.get("market_cap_usd")),
    }
    return {"total": round(sum(b.values()), 2), "breakdown": b}


def risk_flags(cand: dict) -> list:
    """Human-readable risk flags; empty list = no flag tripped."""
    flags = []
    liq = cand.get("liquidity_usd")
    if liq is not None and liq < LIQ_MIN_USD:
        flags.append(f"LOW_LIQUIDITY (${liq:,.0f} < ${LIQ_MIN_USD:,})")
    vol = cand.get("volatility_24h_pct")
    if vol is not None and vol > VOLATILITY_MAX_PCT:
        flags.append(f"HIGH_VOLATILITY ({vol:.1f}% > {VOLATILITY_MAX_PCT:.0f}%)")
    v24, lq = cand.get("volume_24h_usd"), cand.get("liquidity_usd")
    if v24 is not None and lq:
        if v24 / lq < VOL_LIQ_MIN:
            flags.append(f"LOW_TURNOVER (vol/liq {v24 / lq:.3f} < {VOL_LIQ_MIN})")
    created = cand.get("pool_created_at")
    if created:
        try:
            dt = datetime.datetime.fromisoformat(created.replace("Z", "+00:00"))
            age_h = (datetime.datetime.now(datetime.timezone.utc) - dt).total_seconds() / 3600
            if age_h < POOL_MIN_AGE_HOURS:
                flags.append(f"NEW_POOL ({age_h:.1f}h old < {POOL_MIN_AGE_HOURS}h)")
        except ValueError:
            pass
    if not cand.get("pool_address"):
        flags.append("NO_SOLANA_POOL_DATA")
    return flags


# ---------------------------------------------------------------- fetching

class FetchError(Exception):
    pass


class DataSource:
    """Fetches from live APIs, or from real captured fixtures in demo mode.

    Live mode respects rate limits: >=1s between calls, retry on HTTP 429
    with exponential backoff (up to 3 tries). On live failure the caller may
    fall back to fixtures; that fallback is reported, never silent.
    """

    def __init__(self, mode: str):
        assert mode in ("live", "demo")
        self.mode = mode
        self.calls: list = []          # provenance: {endpoint, fetched_at, source}
        self.used_fallback = False
        self._last_call = 0.0

    # -- fixtures ------------------------------------------------------
    def _fixture(self, name: str):
        path = SAMPLE_DIR / name
        if not path.exists():
            raise FetchError(f"fixture missing: {name}")
        with open(path, encoding="utf-8") as f:
            return json.load(f)

    # -- live ----------------------------------------------------------
    def _get_live(self, url: str):
        wait = 1.0 - (time.monotonic() - self._last_call)
        if wait > 0:
            time.sleep(wait)
        last_err = None
        for attempt in range(3):
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "LongTail-Scout/1.0"})
                with urllib.request.urlopen(req, timeout=30) as resp:
                    self._last_call = time.monotonic()
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as e:
                last_err = e
                if e.code == 429:
                    backoff = 5 * (2 ** attempt)
                    print(f"  [rate-limit] HTTP 429, backing off {backoff}s ...", file=sys.stderr)
                    time.sleep(backoff)
                    continue
                raise FetchError(f"HTTP {e.code} for {url}")
            except (urllib.error.URLError, TimeoutError) as e:
                last_err = e
                time.sleep(2 * (attempt + 1))
        raise FetchError(f"live fetch failed after retries: {url} ({last_err})")

    def get(self, url: str, fixture_name: str | None = None):
        """Fetch one endpoint; records provenance. Demo mode uses fixtures."""
        fetched_at = utcnow_iso()
        if self.mode == "demo":
            if fixture_name is None:
                raise FetchError(f"no fixture for {url} (demo mode)")
            data = self._fixture(fixture_name)
            self.calls.append({"endpoint": url, "fetched_at": fetched_at,
                               "source": f"fixture:{fixture_name}"})
            return data
        try:
            data = self._get_live(url)
        except FetchError:
            if fixture_name is not None:
                self.used_fallback = True
                print(f"  [fallback] live call failed, using cached fixture {fixture_name}",
                      file=sys.stderr)
                data = self._fixture(fixture_name)
                self.calls.append({"endpoint": url, "fetched_at": fetched_at,
                                   "source": f"fixture-fallback:{fixture_name}"})
                return data
            raise
        self.calls.append({"endpoint": url, "fetched_at": fetched_at, "source": "live"})
        return data


# ---------------------------------------------------------------- scans

def _f(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def scan_trending(ds: DataSource) -> list:
    """Long-tail candidates from GeckoTerminal Solana trending pools."""
    pools = ds.get(GT_TRENDING_URL, "geckoterminal_trending_pools.json")
    # Context: what CoinGecko itself calls trending (not scored, shown as context).
    try:
        ds.get(CG_TRENDING_URL, "coingecko_trending.json")
    except FetchError as e:
        print(f"  [warn] CoinGecko trending unavailable: {e}", file=sys.stderr)
    cands = []
    for pool in pools.get("data", [])[:10]:
        a = pool.get("attributes", {})
        rel = pool.get("relationships", {}).get("base_token", {}).get("data", {})
        mint = (rel.get("id") or "").removeprefix("solana_")
        pool_addr = a.get("address") or ""
        if not is_valid_solana_address(pool_addr):
            print(f"  [skip] invalid pool address: {pool_addr!r}", file=sys.stderr)
            continue
        if mint and not is_valid_solana_address(mint):
            print(f"  [skip] invalid mint: {mint!r}", file=sys.stderr)
            continue
        vol = a.get("volume_usd", {}) or {}
        chg = a.get("price_change_percentage", {}) or {}
        cand = {
            "name": a.get("name", "?"),
            "symbol": (a.get("name") or "?").split(" / ")[0],
            "mint": mint or None,
            "pool_address": pool_addr,
            "dex": (pool.get("relationships", {}).get("dex", {}).get("data", {}) or {}).get("id"),
            "price_usd": _f(a.get("base_token_price_usd")),
            "liquidity_usd": _f(a.get("reserve_in_usd")),
            "volume_24h_usd": _f(vol.get("h24")),
            "change_24h_pct": _f(chg.get("h24")),
            "change_7d_pct": None,
            "fdv_usd": _f(a.get("fdv_usd")),
            "market_cap_usd": _f(a.get("market_cap_usd")),
            "pool_created_at": a.get("pool_created_at"),
            "volatility_24h_pct": None,
            "sources": {
                "price_liquidity_volume": GT_TRENDING_URL,
                "pool": GT_POOL_URL.format(address=pool_addr),
            },
        }
        cands.append(cand)

    # Volatility from 24h hourly OHLCV, top 5 pools only (rate-limit friendly).
    for cand in cands[:5]:
        addr = cand["pool_address"]
        fixture = "geckoterminal_pool_blip_ohlcv_24h.json" if ds.mode == "demo" else None
        # In demo mode only the Blip pool has a captured OHLCV fixture.
        if ds.mode == "demo" and addr != "2SsqUyn6b56CVFYPuntD7Yjz9XMZVVjEq6CFySjof46c":
            continue
        try:
            ohlcv = ds.get(GT_OHLCV_URL.format(address=addr), fixture)
            rows = ohlcv.get("data", {}).get("attributes", {}).get("ohlcv_list", [])
            cand["volatility_24h_pct"] = volatility_from_ohlcv(rows)
            cand["sources"]["volatility_ohlcv"] = GT_OHLCV_URL.format(address=addr)
        except FetchError as e:
            print(f"  [warn] OHLCV unavailable for {addr[:8]}...: {e}", file=sys.stderr)
    return cands


def scan_markets(ds: DataSource, query: str) -> list:
    """Candidates from CoinGecko /coins/markets (category or ticker search).

    Long-tail filter: market cap below $50M. The top 100 coins in the
    solana-ecosystem category are all above $78M, so category mode pages
    through the list (pages 1-2, 100 per page) to reach the real long tail.
    Ticker mode matches symbol/name.
    """
    is_ticker = query.lower() not in ("solana-ecosystem",)
    category = "solana-ecosystem" if is_ticker else query
    if is_ticker:
        markets = ds.get(
            CG_MARKETS_URL.format(category=category, per_page=100, page=1),
            "coingecko_markets_solana_ecosystem.json")
    elif ds.mode == "demo":
        # Demo fixture is the real page-2 response (ranks 101-200), where the
        # sub-$50M long tail actually lives.
        markets = ds.get(
            CG_MARKETS_URL.format(category=category, per_page=100, page=2),
            "coingecko_markets_solana_ecosystem_p2.json")
    else:
        markets = []
        for page in (1, 2):
            markets += ds.get(
                CG_MARKETS_URL.format(category=category, per_page=100, page=page), None)
    cands = []
    for m in markets:
        if is_ticker:
            q = query.lower()
            if q not in (m.get("symbol") or "").lower() and q not in (m.get("name") or "").lower():
                continue
        mcap = _f(m.get("market_cap"))
        if mcap is not None and mcap >= LONG_TAIL_MCAP_MAX_USD and not is_ticker:
            continue  # not long-tail in category mode
        cand = {
            "name": m.get("name"),
            "symbol": (m.get("symbol") or "").upper(),
            "mint": None,
            "pool_address": None,
            "dex": None,
            "price_usd": _f(m.get("current_price")),
            "liquidity_usd": None,
            "volume_24h_usd": _f(m.get("total_volume")),
            "change_24h_pct": _f(m.get("price_change_percentage_24h")),
            "change_7d_pct": _f(m.get("price_change_percentage_7d_in_currency")),
            "fdv_usd": _f(m.get("fully_diluted_valuation")),
            "market_cap_usd": mcap,
            "pool_created_at": None,
            "volatility_24h_pct": None,
            "sources": {
                "price_volume_market_cap": CG_MARKETS_URL.format(category=category, per_page=100, page=1),
            },
        }
        # 7d change from the market chart (ticker mode only: one candidate,
        # so this stays rate-limit friendly; category mode skips it).
        if is_ticker and cand["change_7d_pct"] is None and m.get("id"):
            fixture = "coingecko_market_chart_solana_7d.json" if (ds.mode == "demo" and m.get("id") == "solana") else None
            try:
                chart = ds.get(CG_CHART_URL.format(coin_id=m.get("id")), fixture)
                prices = chart.get("prices", [])
                if len(prices) >= 2:
                    first, last = prices[0][1], prices[-1][1]
                    if first:
                        cand["change_7d_pct"] = round((last - first) / first * 100, 2)
                        cand["sources"]["chart_7d"] = CG_CHART_URL.format(coin_id=m.get("id"))
            except FetchError:
                pass
        cands.append(cand)
    return cands


def run_scan(query: str, mode: str, out_dir: Path):
    ds = DataSource(mode)
    print(f"LongTail Scout v{VERSION}  |  query={query!r}  mode={mode}")
    if query.lower() == "trending":
        cands = scan_trending(ds)
    else:
        cands = scan_markets(ds, query)
    if not cands:
        print(f"No long-tail candidates found for query {query!r}.")
        print("Try: trending | solana-ecosystem | <ticker, e.g. bonk>")
        return None

    for cand in cands:
        cand["score"] = score_token(cand)
        cand["flags"] = risk_flags(cand)
    cands.sort(key=lambda c: c["score"]["total"], reverse=True)
    total_found = len(cands)
    cands = cands[:10]  # report shows the top 10
    for i, cand in enumerate(cands, 1):
        cand["rank"] = i

    generated_at = utcnow_iso()
    report = {
        "project": "LongTail Scout",
        "version": VERSION,
        "generated_at_utc": generated_at,
        "query": query,
        "mode": mode,
        "candidates_found": total_found,
        "candidates_shown": len(cands),
        "fallback_to_fixtures": ds.used_fallback,
        "provenance": ds.calls,
        "method": {
            "score_components": "momentum/25 + liquidity/25 + volume_ratio/20 + volatility/15 + fdv_sanity/15 = 100",
            "risk_thresholds": {
                "liquidity_min_usd": LIQ_MIN_USD,
                "volatility_max_pct": VOLATILITY_MAX_PCT,
                "volume_liquidity_min": VOL_LIQ_MIN,
                "pool_min_age_hours": POOL_MIN_AGE_HOURS,
                "long_tail_mcap_max_usd": LONG_TAIL_MCAP_MAX_USD,
            },
        },
        "candidates": cands,
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "report.json").write_text(json.dumps(report, indent=2, sort_keys=True), encoding="utf-8")
    (out_dir / "report.html").write_text(render_html(report), encoding="utf-8")

    print_scan_table(cands)
    print(f"\nProvenance: {len(ds.calls)} endpoint call(s), fetched {generated_at} (UTC).")
    for call in ds.calls:
        print(f"  - {call['endpoint']}  [{call['source']}]")
    if ds.used_fallback:
        print("WARNING: some live calls failed; cached fixtures were used (see report.json).")
    if mode == "demo":
        print("NOTE: demo mode - figures come from real API responses captured "
              "2026-12-07 (UTC) in data/sample/. Run --live for fresh data.")
    print(f"\nWrote {out_dir / 'report.json'} and {out_dir / 'report.html'}")
    print(f"View it: python3 scout.py serve   (http://127.0.0.1:8000/report.html)")
    return report


def _fmt(x, fmt="{:,.2f}"):
    return fmt.format(x) if x is not None else "n/a"


def print_scan_table(cands: list):
    print(f"\n{'#':>2}  {'Token':<14} {'Price $':>12} {'24h%':>7} {'Liq $':>12} "
          f"{'Vol24 $':>12} {'Vol/Liq':>7} {'Volat%':>7} {'Score':>6}  Flags")
    print("-" * 118)
    for c in cands:
        vl = (c["volume_24h_usd"] / c["liquidity_usd"]) if c.get("volume_24h_usd") and c.get("liquidity_usd") else None
        print(f"{c['rank']:>2}  {c['symbol'][:14]:<14} {_fmt(c.get('price_usd'), '{:,.6f}'):>12} "
              f"{_fmt(c.get('change_24h_pct')):>7} {_fmt(c.get('liquidity_usd'), '{:,.0f}'):>12} "
              f"{_fmt(c.get('volume_24h_usd'), '{:,.0f}'):>12} {_fmt(vl):>7} "
              f"{_fmt(c.get('volatility_24h_pct')):>7} {c['score']['total']:>6.1f}  "
              f"{'; '.join(c['flags']) if c['flags'] else '-'}")
    print(f"\nTop pick: #{cands[0]['rank']} {cands[0]['name']} "
          f"({cands[0]['symbol']}) - score {cands[0]['score']['total']}/100")


# ---------------------------------------------------------------- HTML

def render_html(report: dict) -> str:
    rows = []
    for c in report["candidates"]:
        vl = (c["volume_24h_usd"] / c["liquidity_usd"]) if c.get("volume_24h_usd") and c.get("liquidity_usd") else None
        srcs = "<br>".join(html_mod.escape(s) for s in c.get("sources", {}).values())
        flags = "; ".join(c["flags"]) if c["flags"] else "-"
        flag_cls = "bad" if c["flags"] else "ok"
        pool = c.get("pool_address") or "n/a"
        mint = c.get("mint") or "n/a"
        b = c["score"]["breakdown"]
        rows.append(
            f"<tr><td>{c['rank']}</td><td><b>{html_mod.escape(str(c['symbol']))}</b><br>"
            f"<small>{html_mod.escape(str(c['name']))}</small></td>"
            f"<td>${_fmt(c.get('price_usd'), '{:,.6f}')}</td>"
            f"<td>{_fmt(c.get('change_24h_pct'))}%</td>"
            f"<td>${_fmt(c.get('liquidity_usd'), '{:,.0f}')}</td>"
            f"<td>${_fmt(c.get('volume_24h_usd'), '{:,.0f}')}</td>"
            f"<td>{_fmt(vl)}</td><td>{_fmt(c.get('volatility_24h_pct'))}%</td>"
            f"<td>{_fmt(c.get('fdv_usd'), '{:,.0f}')}<br><small>mc ${_fmt(c.get('market_cap_usd'), '{:,.0f}')}</small></td>"
            f"<td><b>{c['score']['total']:.1f}</b><br><small>mom {b['momentum']} / liq {b['liquidity']} / "
            f"vol {b['volume_ratio']} / volat {b['volatility']} / fdv {b['fdv_sanity']}</small></td>"
            f"<td class='{flag_cls}'>{html_mod.escape(flags)}</td>"
            f"<td><small><code>{html_mod.escape(pool)}</code><br>mint <code>{html_mod.escape(mint)}</code></small></td>"
            f"<td><small>{srcs}</small></td></tr>"
        )
    prov = "".join(
        f"<li><code>{html_mod.escape(p['endpoint'])}</code> - {html_mod.escape(p['source'])}"
        f" - {html_mod.escape(p['fetched_at'])}</li>" for p in report["provenance"]
    )
    warn = ""
    if report["fallback_to_fixtures"]:
        warn = "<p class='warn'>WARNING: live calls failed for some endpoints; cached fixtures were used.</p>"
    if report["mode"] == "demo":
        warn += ("<p class='warn'>Demo mode: figures are real API responses captured "
                 "2026-12-07 (UTC), stored in data/sample/. Run with --live for fresh data.</p>")
    return f"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8">
<title>LongTail Scout - {html_mod.escape(report['query'])} report</title>
<style>
body{{font-family:system-ui,-apple-system,Segoe UI,Roboto,sans-serif;margin:24px;color:#111;background:#fafafa}}
h1{{font-size:26px}} .sub{{color:#555}}
table{{border-collapse:collapse;width:100%;background:#fff;font-size:13px}}
th,td{{border:1px solid #ddd;padding:7px 8px;text-align:left;vertical-align:top}}
th{{background:#0f172a;color:#fff}} tr:nth-child(even){{background:#f3f4f6}}
.bad{{color:#b91c1c;font-weight:700}} .ok{{color:#15803d}}
.warn{{background:#fef3c7;border:1px solid #f59e0b;padding:10px}}
code{{font-size:11px;word-break:break-all}}
footer{{color:#555;font-size:13px;margin-top:18px}}
</style></head><body>
<h1>LongTail Scout - Solana long-tail due diligence</h1>
<p class="sub">Query: <b>{html_mod.escape(report['query'])}</b> &nbsp;|&nbsp; Mode: {html_mod.escape(report['mode'])}
&nbsp;|&nbsp; Generated: {html_mod.escape(report['generated_at_utc'])} (UTC)
&nbsp;|&nbsp; Score = momentum/25 + liquidity/25 + volume ratio/20 + volatility/15 + FDV sanity/15</p>
{warn}
<table><tr><th>#</th><th>Token</th><th>Price</th><th>24h %</th><th>Liquidity</th>
<th>Vol 24h</th><th>Vol/Liq</th><th>Volat. 24h</th><th>FDV</th><th>Score /100</th>
<th>Risk flags</th><th>Solana pool / mint</th><th>Source endpoint</th></tr>
{''.join(rows)}</table>
<h2>Provenance - every number traces to its source</h2>
<ul>{prov}</ul>
<p>Risk flags: liquidity &lt; $10,000; 24h volatility &gt; 80%; volume/liquidity &lt; 0.05;
pool younger than 24h. Volatility is computed from 24h hourly OHLCV from GeckoTerminal.
This report is not investment advice. Do your own research.</p>
<footer>Data by CoinGecko API &amp; GeckoTerminal (CoinGecko's onchain API).<br>
LongTail Scout v{VERSION} - built Dec 2026 for the Long Tail hackathon (CoinGecko API x Superteam Earn).
Source: <a href="https://github.com/wx123ai/long-tail-agent">github.com/wx123ai/long-tail-agent</a></footer>
</body></html>
"""


# ---------------------------------------------------------------- serve

def serve(out_dir: Path, port: int):
    out_dir.mkdir(parents=True, exist_ok=True)
    os.chdir(out_dir)
    server = ThreadingHTTPServer(("127.0.0.1", port), SimpleHTTPRequestHandler)
    print(f"Serving {out_dir} at http://127.0.0.1:{port}/report.html")
    print("Press Ctrl-C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


# ---------------------------------------------------------------- CLI

def main(argv=None) -> int:
    p = argparse.ArgumentParser(prog="scout.py", description="LongTail Scout - Solana long-tail token due diligence")
    sub = p.add_subparsers(dest="cmd", required=True)
    ps = sub.add_parser("scan", help="scan long-tail Solana tokens and write report.json + report.html")
    ps.add_argument("--query", required=True, help="trending | solana-ecosystem (category) | <ticker, e.g. bonk>")
    ps.add_argument("--live", action="store_true", help="fetch live APIs (default, falls back to fixtures on failure)")
    ps.add_argument("--demo", action="store_true", help="use captured real-API fixtures in data/sample/")
    ps.add_argument("--out", default=str(DEFAULT_OUT), help="output folder (default: report/)")
    pv = sub.add_parser("serve", help="serve the report folder on localhost")
    pv.add_argument("--port", type=int, default=8000)
    pv.add_argument("--dir", default=str(DEFAULT_OUT))
    args = p.parse_args(argv)

    if args.cmd == "scan":
        mode = "demo" if args.demo else "live"
        report = run_scan(args.query, mode, Path(args.out))
        return 0 if report else 1
    if args.cmd == "serve":
        serve(Path(args.dir), args.port)
        return 0
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
