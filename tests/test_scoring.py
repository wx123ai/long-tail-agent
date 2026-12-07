"""Deterministic tests for LongTail Scout scoring, flags and address validation.

Stdlib unittest only. All tests run on fixed fixtures / hand-built inputs,
so the suite is identical on every run (run it twice, outputs identical).
"""
import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import scout  # noqa: E402


class TestSolanaAddress(unittest.TestCase):
    def test_valid_base58(self):
        # 44-char mint and 43-char pool address, both real addresses from
        # the captured GeckoTerminal fixture (32 bytes -> 43/44 base58 chars).
        self.assertTrue(scout.is_valid_solana_address("2SsqUyn6b56CVFYPuntD7Yjz9XMZVVjEq6CFySjof46c"))
        self.assertTrue(scout.is_valid_solana_address("So11111111111111111111111111111111111111112"))
        self.assertTrue(scout.is_valid_solana_address("cb4GFRgEitfu5qtxfRMiqzsaVPwgbD3HEor4cs2jFpn"))

    def test_rejects_bad_addresses(self):
        self.assertFalse(scout.is_valid_solana_address("2SsqUyn6b56CVFYPuntD7Yjz9XMZVVjEq6CFySjof4"))  # 42 chars
        self.assertFalse(scout.is_valid_solana_address("2SsqUyn6b56CVFYPuntD7Yjz9XMZVVjEq6CFySjof46cc"))  # 45 chars
        self.assertFalse(scout.is_valid_solana_address("0SsqUyn6b56CVFYPuntD7Yjz9XMZVVjEq6CFySjof46c"))  # '0' not base58
        self.assertFalse(scout.is_valid_solana_address("OSsqUyn6b56CVFYPuntD7Yjz9XMZVVjEq6CFySjof46c"))  # 'O' not base58
        self.assertFalse(scout.is_valid_solana_address("ISsqUyn6b56CVFYPuntD7Yjz9XMZVVjEq6CFySjof46c"))  # 'I' not base58
        self.assertFalse(scout.is_valid_solana_address("lsqUyn6b56CVFYPuntD7Yjz9XMZVVjEq6CFySjof46c"))  # 'l' not base58
        self.assertFalse(scout.is_valid_solana_address(""))
        self.assertFalse(scout.is_valid_solana_address(None))
        self.assertFalse(scout.is_valid_solana_address(12345))


class TestScoring(unittest.TestCase):
    def test_scores_bounded_0_to_100(self):
        for chg in (-100, -50, 0, 50, 200):
            self.assertTrue(0 <= scout.score_momentum(chg) <= 25)
        for liq in (0, 1, 10_000, 100_000, 1_000_000, 10**9):
            self.assertTrue(0 <= scout.score_liquidity(liq) <= 25)
        self.assertEqual(scout.score_liquidity(10_000), 0.0)
        self.assertEqual(scout.score_liquidity(1_000_000), 25.0)
        for vol in (None, 0, 20, 50, 80, 200):
            self.assertTrue(0 <= scout.score_volatility(vol) <= 15)
        self.assertEqual(scout.score_volatility(10), 15.0)
        self.assertEqual(scout.score_volatility(100), 0.0)
        self.assertEqual(scout.score_volatility(None), 7.5)

    def test_volume_ratio(self):
        self.assertEqual(scout.score_volume_ratio(100_000, 500_000), 20.0)  # 0.2x healthy
        self.assertEqual(scout.score_volume_ratio(1_000, 500_000), 0.8)     # 0.002x -> scaled down
        self.assertEqual(scout.score_volume_ratio(0, 500_000), 0.0)
        self.assertEqual(scout.score_volume_ratio(100_000, None), 0.0)

    def test_fdv_sanity(self):
        self.assertEqual(scout.score_fdv_sanity(2_000_000, 1_000_000), 15.0)   # 2x sane
        self.assertEqual(scout.score_fdv_sanity(20_000_000, 1_000_000), 0.0)  # 20x insane
        self.assertEqual(scout.score_fdv_sanity(None, 1_000_000), 7.5)        # no data -> neutral

    def test_total_is_sum_and_deterministic(self):
        cand = {"change_24h_pct": 12.5, "change_7d_pct": None, "liquidity_usd": 96_208.0,
                "volume_24h_usd": 396_502.0, "volatility_24h_pct": 35.0,
                "fdv_usd": 700_000.0, "market_cap_usd": 700_000.0}
        first = scout.score_token(cand)
        second = scout.score_token(cand)
        self.assertEqual(first, second)
        self.assertAlmostEqual(first["total"], sum(first["breakdown"].values()))
        self.assertTrue(0 <= first["total"] <= 100)

    def test_momentum_ordering(self):
        self.assertGreater(scout.score_momentum(40), scout.score_momentum(0))
        self.assertGreater(scout.score_momentum(0), scout.score_momentum(-40))


class TestVolatility(unittest.TestCase):
    def test_from_real_ohlcv_fixture(self):
        fixture = Path(__file__).resolve().parent.parent / "data" / "sample" / "geckoterminal_pool_blip_ohlcv_24h.json"
        rows = json.loads(fixture.read_text())["data"]["attributes"]["ohlcv_list"]
        vol = scout.volatility_from_ohlcv(rows)
        self.assertIsNotNone(vol)
        self.assertTrue(0 < vol < 200)

    def test_bad_input_returns_none(self):
        self.assertIsNone(scout.volatility_from_ohlcv([]))
        self.assertIsNone(scout.volatility_from_ohlcv(None))
        self.assertIsNone(scout.volatility_from_ohlcv([[1, 2]]))


class TestRiskFlags(unittest.TestCase):
    def _cand(self, **kw):
        base = {"liquidity_usd": 100_000, "volume_24h_usd": 50_000,
                "volatility_24h_pct": 30.0, "pool_created_at": "2024-01-01T00:00:00Z",
                "pool_address": "2SsqUyn6b56CVFYPuntD7Yjz9XMZVVjEq6CFySjof46c"}
        base.update(kw)
        return base

    def test_clean_token_has_no_flags(self):
        self.assertEqual(scout.risk_flags(self._cand()), [])

    def test_each_flag_trips(self):
        self.assertTrue(any("LOW_LIQUIDITY" in f for f in scout.risk_flags(self._cand(liquidity_usd=5_000))))
        self.assertTrue(any("HIGH_VOLATILITY" in f for f in scout.risk_flags(self._cand(volatility_24h_pct=95.0))))
        self.assertTrue(any("LOW_TURNOVER" in f for f in scout.risk_flags(self._cand(volume_24h_usd=1_000))))
        self.assertTrue(any("NEW_POOL" in f for f in scout.risk_flags(
            self._cand(pool_created_at="2026-12-07T15:00:00Z"))))
        self.assertTrue(any("NO_SOLANA_POOL_DATA" in f for f in scout.risk_flags(self._cand(pool_address=None))))


class TestFixturesAreRealShapes(unittest.TestCase):
    def test_trending_pools_fixture_shape(self):
        fixture = Path(__file__).resolve().parent.parent / "data" / "sample" / "geckoterminal_trending_pools.json"
        data = json.loads(fixture.read_text())
        self.assertIn("data", data)
        self.assertGreater(len(data["data"]), 0)
        pool = data["data"][0]
        self.assertEqual(pool["type"], "pool")
        self.assertTrue(scout.is_valid_solana_address(pool["attributes"]["address"]))

    def test_demo_scan_is_deterministic(self):
        """Same demo inputs -> same scores (timestamps may differ, scores must not)."""
        import tempfile
        with tempfile.TemporaryDirectory() as d1, tempfile.TemporaryDirectory() as d2:
            r1 = scout.run_scan("trending", "demo", Path(d1))
            r2 = scout.run_scan("trending", "demo", Path(d2))
        self.assertIsNotNone(r1)
        self.assertEqual(
            [(c["symbol"], c["score"]["total"]) for c in r1["candidates"]],
            [(c["symbol"], c["score"]["total"]) for c in r2["candidates"]],
        )
        self.assertGreater(len(r1["candidates"]), 0)


if __name__ == "__main__":
    unittest.main(verbosity=2)
