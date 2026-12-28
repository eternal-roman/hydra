"""
HYDRA Balance & Asset Conversion Test Suite
Validates staked asset detection, asset name normalization,
USD conversion, and engine balance initialization from exchange data.
"""

import os

from hydra_agent import HydraAgent
from hydra_engine import HydraEngine
from hydra_kraken_cli import KrakenCLI

# ═══════════════════════════════════════════════════════════════
# TEST: Staked asset detection
# ═══════════════════════════════════════════════════════════════


class TestStakedAssets:
    def test_empty_string_not_staked(self):
        assert KrakenCLI._is_staked("") is False


# ═══════════════════════════════════════════════════════════════
# TEST: Asset name normalization
# ═══════════════════════════════════════════════════════════════


# ═══════════════════════════════════════════════════════════════
# TEST: USD balance computation
# ═══════════════════════════════════════════════════════════════


class TestComputeBalanceUsd:
    """Tests _compute_balance_usd using a minimal HydraAgent with mocked engines."""

    def _make_agent(self):
        """Create a HydraAgent-like object with engines that have known prices."""
        agent = object.__new__(HydraAgent)
        agent.engines = {}

        # Create engines with known prices (no full init, just set prices)
        for pair, price in [("SOL/USDC", 130.0), ("BTC/USDC", 84000.0), ("SOL/BTC", 0.001547)]:
            engine = object.__new__(HydraEngine)
            engine.prices = [price]
            agent.engines[pair] = engine

        return agent

    def test_staked_excluded_from_tradable(self):
        agent = self._make_agent()
        result = agent._compute_balance_usd(
            {
                "BTC": 1.0,
                "BTC.B": 0.5,
                "USDC": 100.0,
            }
        )
        # Total includes staked: 84000 + 42000 + 100 = 126100
        assert result["total_usd"] == 126100.0
        # Tradable excludes staked: 84000 + 100 = 84100
        assert result["tradable_usd"] == 84100.0
        # Staked: 0.5 * 84000 = 42000
        assert result["staked_usd"] == 42000.0

    def test_unknown_asset_valued_at_zero(self):
        agent = self._make_agent()
        result = agent._compute_balance_usd({"DOGE": 1000.0})
        assert result["total_usd"] == 0
        # Asset still appears in breakdown
        assert len(result["assets"]) == 1
        assert result["assets"][0]["usd_value"] == 0


# ═══════════════════════════════════════════════════════════════
# TEST: Asset price derivation
# ═══════════════════════════════════════════════════════════════


class TestGetAssetPrices:
    def test_btc_derived_from_sol_btc_when_no_direct_pair(self):
        """If BTC/USDC engine has no prices, derive BTC from SOL/USDC and SOL/BTC."""
        agent = object.__new__(HydraAgent)
        agent.engines = {}

        sol_usdc = object.__new__(HydraEngine)
        sol_usdc.prices = [130.0]
        agent.engines["SOL/USDC"] = sol_usdc

        sol_btc = object.__new__(HydraEngine)
        sol_btc.prices = [0.001547]  # 1 SOL = 0.001547 BTC
        agent.engines["SOL/BTC"] = sol_btc

        btc_usdc = object.__new__(HydraEngine)
        btc_usdc.prices = []  # No data yet
        agent.engines["BTC/USDC"] = btc_usdc

        prices = agent._get_asset_prices()
        # BTC = SOL_USD / SOL_BTC = 130 / 0.001547 ≈ 84034
        assert abs(prices["BTC"] - 130.0 / 0.001547) < 1.0


# ═══════════════════════════════════════════════════════════════
# TEST: Engine balance initialization from exchange
# ═══════════════════════════════════════════════════════════════


class TestEngineBalanceInit:
    def test_engine_position_sizing_uses_real_balance(self):
        """With real balance ($500), position sizer should produce tradeable sizes."""
        engine = HydraEngine(initial_balance=500.0, asset="SOL/USDC")
        # At confidence 0.7, Kelly edge = 0.4, quarter-Kelly = 0.10
        # Position value = 0.10 * 500 = $50, size = 50/130 ≈ 0.38 SOL
        size = engine.sizer.calculate(0.7, engine.balance, 130.0, "SOL/USDC")
        assert size > 0, "Real balance should produce tradeable position size"
        assert size >= 0.1, "Position should meet SOL minimum order size (0.1)"

    class _NullBalanceStream:
        """Stub BalanceStream for tests — declares unhealthy so
        _get_real_quote_balance falls through to _cached_balance."""

        healthy = False

        def latest_balances(self):  # pragma: no cover — never called
            return {}

    def _bare_agent_for_balance_tests(
        self, cached_balance: dict, pair_prices: dict, paper: bool = False
    ) -> HydraAgent:
        """Construct a bare HydraAgent skeleton wired for _set_engine_balances.

        v2.11.0 routes non-USD-quoted pairs through the real-holding path in
        LIVE mode (paper=False) so we test the info-only transitions here.
        Paper mode preserves the pre-v2.11.0 USD→quote conversion path for
        backward compatibility with paper-only strategy simulations.
        """
        agent = object.__new__(HydraAgent)
        agent.paper = paper
        agent.balance_stream = self._NullBalanceStream()
        agent._cached_balance = cached_balance
        agent.pairs = list(pair_prices.keys())
        agent.engines = {}
        for pair, price in pair_prices.items():
            engine = HydraEngine(initial_balance=0.0, asset=pair)
            engine.prices = [price]
            agent.engines[pair] = engine
        return agent

    def test_btc_quoted_balance_uses_real_holding_when_btc_held(self):
        # Legacy opt-in path; no pytest fixture — this file also runs
        # under its own __main__ runner in CI.
        prev = os.environ.get("HYDRA_BRIDGE_TRADING")
        os.environ["HYDRA_BRIDGE_TRADING"] = "1"
        try:
            self._test_btc_quoted_balance_uses_real_holding_when_btc_held_body()
        finally:
            if prev is None:
                os.environ.pop("HYDRA_BRIDGE_TRADING", None)
            else:
                os.environ["HYDRA_BRIDGE_TRADING"] = prev

    def _test_btc_quoted_balance_uses_real_holding_when_btc_held_body(self):
        """v2.11.0: SOL/BTC engine balance = real BTC holding, not a USD
        conversion. tradable=True when the holding exceeds costmin."""
        real_btc = 0.00300
        agent = self._bare_agent_for_balance_tests(
            cached_balance={"USDC": 100.0, "XXBT": real_btc},
            pair_prices={"SOL/USDC": 130.0, "BTC/USDC": 60000.0, "SOL/BTC": 0.002167},
        )
        agent._set_engine_balances(per_pair_usd=100.0)

        # Per-quote pools (v2.28): the real 100 USDC pool splits across the
        # two USDC-quoted pairs — a uniform 100-each slice would let the
        # engines double-spend the account.
        assert agent.engines["SOL/USDC"].balance == 50.0
        assert agent.engines["SOL/USDC"].tradable is True
        assert agent.engines["BTC/USDC"].balance == 50.0
        assert agent.engines["BTC/USDC"].tradable is True

        # SOL/BTC: real BTC holding, not a USD-derived phantom
        sol_btc = agent.engines["SOL/BTC"]
        assert abs(sol_btc.balance - real_btc) < 1e-12, (
            f"SOL/BTC should hold real BTC amount {real_btc}, got {sol_btc.balance}"
        )
        assert sol_btc.tradable is True

    def test_refresh_tradable_activates_when_btc_arrives(self):
        # Legacy opt-in path; no pytest fixture — this file also runs
        # under its own __main__ runner in CI.
        prev = os.environ.get("HYDRA_BRIDGE_TRADING")
        os.environ["HYDRA_BRIDGE_TRADING"] = "1"
        try:
            self._test_refresh_tradable_activates_when_btc_arrives_body()
        finally:
            if prev is None:
                os.environ.pop("HYDRA_BRIDGE_TRADING", None)
            else:
                os.environ["HYDRA_BRIDGE_TRADING"] = prev

    def _test_refresh_tradable_activates_when_btc_arrives_body(self):
        """v2.11.0: _refresh_tradable_flags re-seats the flag when real BTC
        appears mid-session (e.g., BTC/USDC fill or user deposit). The
        engine transitions False→True and the equity baseline resets."""
        agent = self._bare_agent_for_balance_tests(
            cached_balance={"USDC": 100.0},
            pair_prices={"SOL/USDC": 130.0, "BTC/USDC": 60000.0, "SOL/BTC": 0.002167},
        )
        agent._set_engine_balances(per_pair_usd=100.0 / 3)
        sol_btc = agent.engines["SOL/BTC"]
        assert sol_btc.tradable is False

        # BTC balance arrives (simulate a fill or deposit)
        agent._cached_balance = {"USDC": 70.0, "XXBT": 0.0005}
        agent._refresh_tradable_flags()
        assert sol_btc.tradable is True, "engine must activate once BTC is held"
        assert abs(sol_btc.balance - 0.0005) < 1e-12
        # Equity baseline re-seated cleanly
        assert sol_btc.initial_balance == sol_btc.balance + sol_btc.position.size * 0.002167
        assert sol_btc.peak_equity == sol_btc.initial_balance
        assert sol_btc.max_drawdown == 0.0

    def test_refresh_tradable_deactivates_when_btc_depleted(self):
        # Legacy opt-in path; no pytest fixture — this file also runs
        # under its own __main__ runner in CI.
        prev = os.environ.get("HYDRA_BRIDGE_TRADING")
        os.environ["HYDRA_BRIDGE_TRADING"] = "1"
        try:
            self._test_refresh_tradable_deactivates_when_btc_depleted_body()
        finally:
            if prev is None:
                os.environ.pop("HYDRA_BRIDGE_TRADING", None)
            else:
                os.environ["HYDRA_BRIDGE_TRADING"] = prev

    def _test_refresh_tradable_deactivates_when_btc_depleted_body(self):
        """Symmetric: if BTC is spent down below costmin, the engine flips
        back to info-only on the next refresh."""
        agent = self._bare_agent_for_balance_tests(
            cached_balance={"USDC": 100.0, "XXBT": 0.0005},
            pair_prices={"SOL/USDC": 130.0, "BTC/USDC": 60000.0, "SOL/BTC": 0.002167},
        )
        agent._set_engine_balances(per_pair_usd=100.0 / 3)
        sol_btc = agent.engines["SOL/BTC"]
        assert sol_btc.tradable is True

        # BTC depleted to below costmin (0.00002 BTC)
        agent._cached_balance = {"USDC": 100.0, "XXBT": 0.0}
        agent._refresh_tradable_flags()
        assert sol_btc.tradable is False
        assert sol_btc.balance == 0.0

    def test_paper_mode_preserves_legacy_usd_conversion(self):
        # Legacy opt-in path; no pytest fixture — this file also runs
        # under its own __main__ runner in CI.
        prev = os.environ.get("HYDRA_BRIDGE_TRADING")
        os.environ["HYDRA_BRIDGE_TRADING"] = "1"
        try:
            self._test_paper_mode_preserves_legacy_usd_conversion_body()
        finally:
            if prev is None:
                os.environ.pop("HYDRA_BRIDGE_TRADING", None)
            else:
                os.environ["HYDRA_BRIDGE_TRADING"] = prev

    def _test_paper_mode_preserves_legacy_usd_conversion_body(self):
        """Paper mode must NOT gate on real holdings — strategy simulations
        should work regardless of live-account composition. Preserves the
        pre-v2.11.0 USD→quote conversion so SOL/BTC remains tradable in paper."""
        agent = self._bare_agent_for_balance_tests(
            cached_balance={"USDC": 100.0},  # no BTC anywhere
            pair_prices={"SOL/USDC": 130.0, "BTC/USDC": 60000.0, "SOL/BTC": 0.002167},
            paper=True,
        )
        agent._set_engine_balances(per_pair_usd=33.33)

        sol_btc = agent.engines["SOL/BTC"]
        # Legacy behavior: USD/BTC_price phantom balance, always tradable.
        expected_btc = 33.33 / 60000.0
        assert sol_btc.tradable is True
        assert abs(sol_btc.balance - expected_btc) < 1e-10


class TestAccountRead:
    """A later account read fills the panel and does not reseed engine cash."""

    def test_notices_and_backoff(self):
        from hydra_kraken_cli import balance_failure_notice, balance_retry_delay_s

        lock = {"error": "auth", "error_message": "EGeneral:Temporary lockout"}
        assert "lockout ends" in balance_failure_notice(lock)
        assert balance_retry_delay_s(lock) == 900
        auth = {"error": "auth", "error_message": "Authentication failed."}
        assert "rejected the API key" in balance_failure_notice(auth)
        assert balance_retry_delay_s(auth) == 900
        none = {"error": "auth", "message": "Authentication failed: No Spot API credentials found."}
        assert "No Kraken API key is loaded" in balance_failure_notice(none)
        net = {"error": "network", "error_message": "timeout", "retryable": True}
        assert balance_retry_delay_s(net) == 60.0
        assert "timeout" in balance_failure_notice(net)

    def _agent(self, paper=True):
        agent = object.__new__(HydraAgent)
        agent.demo = False
        agent.paper = paper
        agent.balance_stream = type(
            "S",
            (),
            {"healthy": False, "latest_balances": lambda self: {}},
        )()
        agent._cached_balance = {}
        agent._balance_notice = ""
        agent._balance_source = ""
        agent._balance_retry_mono = 0.0
        agent._balance_ok_until = 0.0
        agent.engines = {"BTC/USD": type("E", (), {"balance": 33.0})()}
        return agent

    def test_refresh_stores_the_account_and_does_not_reseed(self):
        from unittest.mock import patch

        agent = self._agent()
        calls = {"n": 0}

        def fake_balance():
            calls["n"] += 1
            return {"ZUSD": 40.0, "XXBT": 0.01}

        with patch.object(KrakenCLI, "balance", staticmethod(fake_balance)):
            agent._refresh_account_balance()
            assert calls["n"] == 1
            assert agent._cached_balance["ZUSD"] == 40.0
            assert agent._balance_source == "exchange"
            assert agent._balance_notice == ""
            assert agent.engines["BTC/USD"].balance == 33.0
            agent._refresh_account_balance()
            assert calls["n"] == 1
            status = agent._balance_status_payload(agent._cached_balance)
            assert status["ok"] is True
            assert status["message"] == ""

    def test_lockout_does_not_call_again(self):
        from unittest.mock import patch

        agent = self._agent()
        calls = {"n": 0}

        def fake_balance():
            calls["n"] += 1
            return {"error": "api", "error_message": "EGeneral:Temporary lockout"}

        with patch.object(KrakenCLI, "balance", staticmethod(fake_balance)):
            agent._refresh_account_balance()
            agent._refresh_account_balance()
            assert calls["n"] == 1
            assert "lockout ends" in agent._balance_notice
            assert agent.engines["BTC/USD"].balance == 33.0
            status = agent._balance_status_payload({})
            assert status["ok"] is False
            assert "lockout" in status["message"]

    def test_live_stream_snapshot_skips_the_cli(self):
        from unittest.mock import patch

        agent = self._agent(paper=False)
        agent.balance_stream = type(
            "S",
            (),
            {
                "healthy": True,
                "latest_balances": lambda self: {"USD": 5.0},
                "free_view_is_complete": lambda self: True,
            },
        )()
        calls = {"n": 0}

        def fake_balance():
            calls["n"] += 1
            return {"error": "auth", "error_message": "Authentication failed."}

        with patch.object(KrakenCLI, "balance", staticmethod(fake_balance)):
            agent._refresh_account_balance()
            assert calls["n"] == 0
            assert agent._cached_balance == {"USD": 5.0}
            assert agent._balance_source == "stream"
            assert agent.engines["BTC/USD"].balance == 33.0

    def test_live_cli_read_keeps_engine_cash(self):
        from unittest.mock import patch

        agent = self._agent(paper=False)
        with (
            patch.object(KrakenCLI, "balance", staticmethod(lambda: {"ZUSD": 80.0})),
            patch.object(KrakenCLI, "free_balance", staticmethod(lambda: {"ZUSD": 70.0})),
        ):
            agent._refresh_account_balance()
            assert agent._cached_balance == {"ZUSD": 80.0}
            assert agent._cached_free_balance == {"ZUSD": 70.0}
            assert agent.engines["BTC/USD"].balance == 33.0

    def test_live_cli_refresh_accepts_empty_free_balance_and_clears_on_error(self):
        from unittest.mock import patch

        agent = self._agent(paper=False)
        agent._cached_free_balance = {"ZUSD": 500.0}
        with (
            patch.object(KrakenCLI, "balance", staticmethod(lambda: {"ZUSD": 500.0})),
            patch.object(KrakenCLI, "free_balance", staticmethod(lambda: {})),
        ):
            agent._refresh_account_balance()
            assert agent._cached_free_balance == {}

        agent._balance_ok_until = 0.0
        agent._cached_free_balance = {"ZUSD": 250.0}
        with (
            patch.object(KrakenCLI, "balance", staticmethod(lambda: {"ZUSD": 250.0})),
            patch.object(KrakenCLI, "free_balance", staticmethod(lambda: None)),
        ):
            agent._refresh_account_balance()
            assert agent._cached_free_balance is None


# ═══════════════════════════════════════════════════════════════
# RUNNER
# ═══════════════════════════════════════════════════════════════
