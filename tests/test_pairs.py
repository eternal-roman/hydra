"""Pairs."""

import argparse

import pytest

from hydra_config import DEFAULT_QUOTE, HydraConfig, add_config_args
from hydra_engine import PositionSizer
from hydra_kraken_cli import KrakenCLI
from hydra_pair_registry import default_registry

# ── pair constants ──
# HYDRA Dynamic Pair Constants Test Suite


# ═══════════════════════════════════════════════════════════════
# Stub helper
# ═══════════════════════════════════════════════════════════════


class _StubRun:
    def __init__(self, response):
        self._response = response
        self.calls = []
        self._original = None

    def install(self):
        self._original = KrakenCLI._run
        outer = self

        def fake(args, timeout=20):
            outer.calls.append(list(args))
            return outer._response

        KrakenCLI._run = staticmethod(fake)

    def restore(self):
        if self._original is not None:
            KrakenCLI._run = staticmethod(self._original)
            self._original = None


# Real Kraken response shape for SOL/USDC, BTC/USDC (Kraken key: XBTUSDC), SOL/BTC (Kraken key: SOL/BTC)
REAL_KRAKEN_RESPONSE = {
    "SOL/USDC": {
        "pair_decimals": 2,
        "ordermin": "0.02",
        "costmin": "0.5",
        "base": "SOL",
        "quote": "USDC",
        "lot_decimals": 8,
        "tick_size": "0.01",
        "wsname": "SOL/USDC",
        "altname": "SOLUSDC",
        "status": "online",
    },
    "XBTUSDC": {
        "pair_decimals": 2,
        "ordermin": "0.00005",
        "costmin": "0.5",
        "base": "XXBT",
        "quote": "USDC",
        "lot_decimals": 8,
        "tick_size": "0.01",
        "wsname": "XBT/USDC",
        "altname": "XBTUSDC",
        "status": "online",
    },
    "SOL/BTC": {
        "pair_decimals": 7,
        "ordermin": "0.02",
        "costmin": "0.00002",
        "base": "SOL",
        "quote": "XXBT",
        "lot_decimals": 8,
        "tick_size": "0.0000001",
        "wsname": "SOL/XBT",
        "altname": "SOLXBT",
        "status": "online",
    },
}

FRIENDLY_PAIRS = ["SOL/USDC", "SOL/BTC", "BTC/USDC"]


# ═══════════════════════════════════════════════════════════════
# Helpers — reset KrakenCLI.registry between tests for isolation
# ═══════════════════════════════════════════════════════════════


def _reset_registry():
    """Snapshot a fresh default registry into the class-level slot."""
    KrakenCLI.set_registry(default_registry())


def _snapshot_sizer():
    return (dict(PositionSizer.MIN_ORDER_SIZE), dict(PositionSizer.MIN_COST))


def _restore_sizer(snap):
    PositionSizer.MIN_ORDER_SIZE.clear()
    PositionSizer.MIN_ORDER_SIZE.update(snap[0])
    PositionSizer.MIN_COST.clear()
    PositionSizer.MIN_COST.update(snap[1])


# ═══════════════════════════════════════════════════════════════
# TESTS: load_pair_constants
# ═══════════════════════════════════════════════════════════════


class TestLoadPairConstants:
    def setup_method(self):
        _reset_registry()

    def test_batch_unknown_pair_retries_individually(self):
        """`kraken pairs --pair A,B,C` fails the WHOLE batch if one pair is
        unlisted (ZEC/USDC). Auto-pairs then treated every core as unlisted
        and fell back to USD — undoing the funded-USDC switch and leaving
        engines at $0 cash. Recover listed pairs one at a time."""
        err = {"error": "EQuery:Unknown asset pair"}
        btc = {"XBTUSDC": REAL_KRAKEN_RESPONSE["XBTUSDC"]}
        eth = {
            "ETHUSDC": {
                "pair_decimals": 2,
                "ordermin": "0.001",
                "costmin": "0.5",
                "base": "XETH",
                "quote": "USDC",
                "lot_decimals": 8,
                "tick_size": "0.01",
                "wsname": "ETH/USDC",
                "altname": "ETHUSDC",
                "status": "online",
            }
        }
        calls = []
        original = KrakenCLI._run

        def fake(args, timeout=20):
            calls.append(list(args))
            pair_arg = ""
            if "--pair" in args:
                pair_arg = args[args.index("--pair") + 1]
            if "," in pair_arg:
                return err
            if pair_arg.replace("/", "").upper() in ("ZECUSDC",):
                return err
            if "BTC" in pair_arg.upper() or "XBT" in pair_arg.upper():
                return btc
            if "ETH" in pair_arg.upper():
                return eth
            return err

        KrakenCLI._run = staticmethod(fake)
        try:
            result = KrakenCLI.load_pair_constants(["BTC/USDC", "ETH/USDC", "ZEC/USDC"])
        finally:
            KrakenCLI._run = staticmethod(original)

        assert "BTC/USDC" in result
        assert "ETH/USDC" in result
        assert "ZEC/USDC" not in result
        assert any("," in (c[c.index("--pair") + 1] if "--pair" in c else "") for c in calls), (
            "should try the batch first"
        )

    def test_unknown_pair_in_response_passes_through(self):
        """Kraken extra pairs that the registry cannot resolve are dropped
        unless their slashless altname matches a requested form. NIGHT/USD
        is not in the fallback catalog and is not in FRIENDLY_PAIRS."""
        resp = {
            "NIGHT/USD": {
                "pair_decimals": 4,
                "ordermin": "1",
                "costmin": "0.5",
                "base": "NIGHT",
                "quote": "USD",
                "lot_decimals": 8,
                "wsname": "NIGHT/USD",
                "altname": "NIGHTUSD",
            }
        }
        stub = _StubRun(resp)
        stub.install()
        try:
            result = KrakenCLI.load_pair_constants(FRIENDLY_PAIRS)
        finally:
            stub.restore()
        assert result == {}

    def test_non_dict_pair_entry_skipped(self):
        """If a pair entry is not a dict, skip it gracefully."""
        resp = {"SOL/USDC": "not a dict"}
        stub = _StubRun(resp)
        stub.install()
        try:
            result = KrakenCLI.load_pair_constants(FRIENDLY_PAIRS)
        finally:
            stub.restore()
        assert result == {}


# ═══════════════════════════════════════════════════════════════
# TESTS: apply_pair_constants — now overlays the registry
# ═══════════════════════════════════════════════════════════════


class TestApplyPairConstants:
    def setup_method(self):
        _reset_registry()

    def test_preserves_unaffected_entries(self):
        """Existing entries for other pairs should survive."""
        original_sol_btc = KrakenCLI.registry.resolve("SOL/BTC").price_decimals
        loaded = {
            "SOL/USDC": {
                "price_decimals": 3,
                "ordermin": 0.02,
                "costmin": 0.5,
                "base": "SOL",
                "quote": "USDC",
                "lot_decimals": 8,
                "tick_size": None,
            }
        }
        KrakenCLI.apply_pair_constants(loaded)
        assert KrakenCLI.registry.resolve("SOL/BTC").price_decimals == original_sol_btc


# ═══════════════════════════════════════════════════════════════
# TESTS: PositionSizer.apply_pair_limits
# ═══════════════════════════════════════════════════════════════


class TestApplyPairLimits:
    def test_updates_btc_limits(self):
        snap = _snapshot_sizer()
        try:
            sizer = PositionSizer()
            loaded = {
                "BTC/USDC": {"base": "BTC", "quote": "USDC", "ordermin": 0.0001, "costmin": 0.75}
            }
            sizer.apply_pair_limits(loaded)
            assert PositionSizer.MIN_ORDER_SIZE["BTC"] == 0.0001
            assert PositionSizer.MIN_COST["USDC"] == 0.75
        finally:
            _restore_sizer(snap)


# ═══════════════════════════════════════════════════════════════
# TESTS: Fallback behavior
# ═══════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════
# RUNNER
# ═══════════════════════════════════════════════════════════════

# ── pair registry ──
# Tests for hydra_pair_registry — single source of truth for pair metadata.


# ─── Pair value object ───


# ─── Registry resolution ───


def test_alias_variants_unknown_canonical():
    """An asset with no aliases returns just itself."""
    from hydra_pair_registry import _alias_variants

    assert _alias_variants("DOGE") == {"DOGE"}
    assert _alias_variants("") == set()


def test_resolve_unknown_raises():
    reg = default_registry()
    with pytest.raises(KeyError):
        reg.resolve("DOGE/USD")


def test_get_accepts_none_safely():
    reg = default_registry()
    assert reg.get(None) is None
    assert reg.get("") is None


# ─── Quote filtering ───


def test_pairs_by_quote_usdc():
    reg = default_registry()
    usdc_pairs = reg.pairs_by_quote("USDC")
    symbols = {p.cli_format for p in usdc_pairs}
    assert "SOL/USDC" in symbols
    assert "BTC/USDC" in symbols
    assert "SOL/USD" not in symbols


# ─── Asset normalization ───


# ─── Bootstrap from kraken pairs ───


def test_bootstrap_unknown_pair_is_added():
    """If kraken pairs returns a pair we didn't pre-seed, we add it.
    This lets the agent discover new pairs without code changes."""
    reg = default_registry()
    assert "ADA/USD" not in reg
    loaded = {
        "ADA/USD": {
            "price_decimals": 6,
            "ordermin": 10.0,
            "costmin": 0.5,
            "base": "ADA",
            "quote": "USD",
            "lot_decimals": 8,
            "tick_size": "0.000001",
        }
    }
    reg.bootstrap_from_kraken(loaded)
    p = reg.resolve("ADA/USD")
    assert p.base == "ADA"
    assert p.quote == "USD"
    assert p.ordermin == 10.0


# ─── Format helpers ───

# ── config ──
# Tests for hydra_config — role-bound trading triangle and runtime config.


# ─── Defaults policy ───


# ─── TradingTriangle ───


# ─── HydraConfig ───


def test_config_primary_quote_alias():
    reg = default_registry()
    cfg = HydraConfig.from_quote("USD", registry=reg)
    assert cfg.primary_quote == "USD" == cfg.quote


def test_config_unsupported_quote_raises():
    reg = default_registry()
    with pytest.raises(ValueError) as exc:
        HydraConfig.from_quote("EUR", registry=reg)
    assert "EUR" in str(exc.value)


def test_config_pair_symbols_helper():
    """Convenience: list of cli_format strings for the triangle pairs."""
    reg = default_registry()
    cfg = HydraConfig.from_quote("USD", registry=reg)
    assert cfg.pair_symbols() == ("SOL/USD", "BTC/USD", "SOL/BTC")


# ─── CLI arg parsing ───


# ─── Env override ───


def test_no_env_no_cli_uses_default(monkeypatch):
    monkeypatch.delenv("HYDRA_QUOTE", raising=False)
    p = argparse.ArgumentParser()
    add_config_args(p)
    args = p.parse_args([])
    cfg = HydraConfig.from_args(args)
    assert cfg.quote == DEFAULT_QUOTE == "USD"
