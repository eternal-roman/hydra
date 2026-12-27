"""--pairs auto portfolio discovery, per-quote balance pools, and the
derivatives-coverage contract that keeps R10 from strangling satellites.
"""

from __future__ import annotations

import json

import pytest

from hydra_agent import HydraAgent, discover_portfolio_pairs, pairs_left_to_exit
from hydra_engine import HydraEngine
from hydra_kraken_cli import KrakenCLI
from hydra_quant_rules import apply_rules

# Live default cores. The SOL triangle is not the default universe.
# ZEC is not a core and a ZEC holding is not a satellite.
CORES = ["BTC/USD", "ETH/USD"]


def _stub_kraken(monkeypatch, balance, constants, satellites="1"):
    monkeypatch.setenv("HYDRA_AUTO_SATELLITES", satellites)
    monkeypatch.setattr(KrakenCLI, "balance", staticmethod(lambda: balance))
    monkeypatch.setattr(
        KrakenCLI,
        "load_pair_constants",
        classmethod(lambda cls, pairs: {p: constants[p] for p in pairs if p in constants}),
    )


NIGHT_USD = {
    "price_decimals": 6,
    "ordermin": 25.0,
    "costmin": 0.5,
    "base": "NIGHT",
    "quote": "USD",
    "lot_decimals": 8,
}
SOL_USDC = {
    "price_decimals": 2,
    "ordermin": 0.02,
    "costmin": 0.5,
    "base": "SOL",
    "quote": "USDC",
    "lot_decimals": 8,
}


def test_held_zec_is_not_traded(monkeypatch):
    """ZEC is not a core, and a holding must not come back as a satellite."""
    monkeypatch.delenv("HYDRA_AUTO_QUOTE", raising=False)
    _stub_kraken(
        monkeypatch,
        {"ZUSD": 100.0, "ZEC": 2.0},
        {
            "ZEC/USD": {
                "price_decimals": 2,
                "ordermin": 0.01,
                "costmin": 0.5,
                "base": "ZEC",
                "quote": "USD",
                "lot_decimals": 8,
            }
        },
    )
    pairs = discover_portfolio_pairs("USD")
    assert pairs == CORES
    assert not any(p.split("/")[0] == "ZEC" for p in pairs)


def test_a_held_coin_takes_no_cash_from_the_cores_unless_asked(monkeypatch):
    _stub_kraken(
        monkeypatch,
        {"ZUSD": 9000.0, "SOL": 5.0},
        {"SOL/USD": {**SOL_USDC, "quote": "USD"}},
        satellites="",
    )
    pairs = discover_portfolio_pairs("USD")
    assert pairs == CORES
    agent = _usd_agent(dict.fromkeys(pairs, 0.0), 9000.0, restored=())
    agent._set_engine_balances(per_pair_usd=4500.0)
    assert _cash(agent) == {"BTC/USD": 4500.0, "ETH/USD": 4500.0}


def test_a_pair_left_out_closes_what_it_opened_and_buys_nothing(tmp_path):
    """Dropping the pair would strand the coins: only its engine sells them."""

    def held(size):
        return {"position": {"size": size}}

    (tmp_path / "hydra_session_snapshot.json").write_text(
        json.dumps(
            {"engines": {"XBT/USDC": held(1), "SOL/USD": held(9), "ADA/USD": held(0)}},
        )
    )
    rows = [("LTC/USD", "PLACED"), ("XRP/USD", "FILLED"), ("SOL/USD", "PLACED")]
    (tmp_path / "hydra_order_journal.json").write_text(
        json.dumps([{"pair": p, "lifecycle": {"state": s}} for p, s in rows])
    )
    assert pairs_left_to_exit(CORES, str(tmp_path)) == ["SOL/USD", "LTC/USD"]
    assert pairs_left_to_exit(CORES, str(tmp_path / "none")) == []

    pairs = [*CORES, "SOL/USD"]
    agent = _usd_agent({p: 500.0 for p in pairs}, 9500.0, restored=())
    built = HydraAgent(pairs, 1500.0, demo=True, ws_port=0, exit_only_pairs=["SOL/USD"]).engines
    for p, engine in agent.engines.items():
        engine.exit_only = built[p].exit_only
    sol = agent.engines["SOL/USD"]
    for size in (9.0, 0.0):  # still holding, then flat: never a share of the pool
        sol.position.size, sol.position.avg_entry = size, 90.0
        agent._set_engine_balances(per_pair_usd=3000.0)
        assert _cash(agent) == {"BTC/USD": 4500.0, "ETH/USD": 4500.0, "SOL/USD": 500.0}
    for engine in agent.engines.values():
        engine.hold_through = engine.trend_overlay = False
        engine.position.size = 1.0
        buys = engine.execute_signal("BUY", 0.95, "more", "MOMENTUM") is not None
        assert buys == (engine is not sol)
        assert engine.execute_signal("SELL", 0.95, "exit", "MOMENTUM").amount >= 1.0


def test_balance_error_falls_back_to_cores(monkeypatch):
    monkeypatch.delenv("HYDRA_AUTO_QUOTE", raising=False)
    _stub_kraken(monkeypatch, {"error": "EAPI:Rate limit"}, {})
    assert discover_portfolio_pairs("USD") == CORES


def test_usd_only_listing_resolves_to_usd(monkeypatch):
    """NIGHT has no USDC pair on Kraken — USD is essential."""
    monkeypatch.delenv("HYDRA_AUTO_QUOTE", raising=False)
    _stub_kraken(
        monkeypatch,
        {"ZUSD": 100.0, "USDC": 100.0, "NIGHT": 500.0},
        {"NIGHT/USD": NIGHT_USD},
    )
    assert discover_portfolio_pairs("USD") == CORES + ["NIGHT/USD"]


BTC_USDC = {
    "price_decimals": 1,
    "ordermin": 0.0001,
    "costmin": 0.5,
    "base": "BTC",
    "quote": "USDC",
    "lot_decimals": 8,
}
ETH_USDC = {
    "price_decimals": 2,
    "ordermin": 0.001,
    "costmin": 0.5,
    "base": "ETH",
    "quote": "USDC",
    "lot_decimals": 8,
}
USDC_CORES = ["BTC/USDC", "ETH/USDC"]


def test_cores_follow_funded_stable_when_usd_empty(monkeypatch):
    """A USDC-only account used to stay on USD cores at $0 cash.
    Cores must spend the stable that is actually held."""
    monkeypatch.delenv("HYDRA_AUTO_QUOTE", raising=False)
    _stub_kraken(
        monkeypatch,
        {"USDC": 27068.32, "XXBT": 0.085},
        {"BTC/USDC": BTC_USDC, "ETH/USDC": ETH_USDC},
    )
    assert discover_portfolio_pairs("USD") == USDC_CORES


def test_cash_and_coins_earning_kraken_rewards_can_be_spent(monkeypatch):
    """Kraken lists them as USDC.F and XBT.F. Read as staked, they stopped every
    buy, and every exit whenever the balance stream was down."""
    held = {"USDC": 1.0, "USDC.F": 27000.0, "XBT.F": 0.05, "ETH.S": 3.0}
    _stub_kraken(monkeypatch, held, {"BTC/USDC": BTC_USDC, "ETH/USDC": ETH_USDC}, satellites="")
    assert discover_portfolio_pairs("USD") == USDC_CORES
    agent = _spend_agent(_NullBalanceStream())
    agent._cached_balance = agent._cached_free_balance = held
    assert [agent._get_real_quote_balance(a) for a in ("USDC", "BTC", "ETH")] == [27001.0, 0.05, 0]


def test_auto_quote_env_forces(monkeypatch):
    monkeypatch.setenv("HYDRA_AUTO_QUOTE", "USD")
    _stub_kraken(
        monkeypatch,
        {"USDC": 100.0, "SOL": 1.0},
        {
            "SOL/USDC": SOL_USDC,
            "SOL/USD": {**SOL_USDC, "quote": "USD"},
            "BTC/USDC": BTC_USDC,
            "ETH/USDC": ETH_USDC,
        },
    )
    # Satellite quote is forced to USD; cores still follow the funded stable.
    assert discover_portfolio_pairs("USD") == USDC_CORES + ["SOL/USD"]


def test_staked_and_dust_excluded(monkeypatch):
    """Bonded holdings can't be sold; sub-ordermin holdings have no
    actionable pair. Neither spawns an engine."""
    monkeypatch.delenv("HYDRA_AUTO_QUOTE", raising=False)
    _stub_kraken(
        monkeypatch,
        {"ZUSD": 100.0, "NIGHT.S": 900.0, "NIGHT": 10.0},  # ordermin 25
        {"NIGHT/USD": NIGHT_USD},
    )
    assert discover_portfolio_pairs("USD") == CORES


def test_unlisted_asset_skipped(monkeypatch):
    monkeypatch.delenv("HYDRA_AUTO_QUOTE", raising=False)
    _stub_kraken(monkeypatch, {"ZUSD": 100.0, "WEIRDCOIN": 5.0}, {})
    assert discover_portfolio_pairs("USD") == CORES


# ─── R10 derivatives-coverage contract ─────────────────────────


def test_uncovered_pair_not_force_held_by_r10():
    """A satellite with no Kraken Futures mapping must not be structurally
    force-held just because funding/OI fields don't exist."""
    result = apply_rules(
        engine_action="BUY",
        quant_output={"positioning_bias": "", "force_hold": False},
        quant_indicators={"derivatives_covered": False, "cvd_divergence_sigma": 0.4},
    )
    assert result.force_hold is False
    assert not any(f.rule_id == "R10" for f in result.triggered)


def test_covered_pair_with_null_fields_still_blacked_out():
    """Coverage is structural: a covered pair with a stale/warming stream
    keeps the R10 fail-safe."""
    result = apply_rules(
        engine_action="BUY",
        quant_output={"positioning_bias": "", "force_hold": False},
        quant_indicators={
            "funding_bps_8h": None,
            "oi_delta_1h_pct": None,
            "oi_price_regime": None,
            "basis_apr_pct": None,
            "cvd_divergence_sigma": None,
        },
    )
    assert result.force_hold is True
    assert any(f.rule_id == "R10" for f in result.triggered)


# ─── per-quote balance pools ───────────────────────────────────


class _NullBalanceStream:
    healthy = False

    def latest_balances(self):
        return {}


def _mixed_quote_agent(cached_balance):
    agent = object.__new__(HydraAgent)
    agent.paper = False
    agent.balance_stream = _NullBalanceStream()
    agent._cached_balance = cached_balance
    agent.pairs = ["SOL/USD", "BTC/USD", "ETH/USDC"]
    agent.engines = {}
    for pair, price in (("SOL/USD", 150.0), ("BTC/USD", 80000.0), ("ETH/USDC", 3000.0)):
        eng = HydraEngine(initial_balance=0.0, asset=pair)
        eng.prices = [price]
        agent.engines[pair] = eng
    return agent


def test_per_quote_pools_fund_from_own_quote():
    """USD engines split the USD pool; the USDC engine gets the USDC pool.
    No engine is funded with money it cannot spend."""
    agent = _mixed_quote_agent({"ZUSD": 200.0, "USDC": 50.0})
    agent._set_engine_balances(per_pair_usd=999.0)  # legacy arg must be ignored live
    assert agent.engines["SOL/USD"].balance == 100.0  # 200 / 2 USD pairs
    assert agent.engines["BTC/USD"].balance == 100.0
    assert agent.engines["ETH/USDC"].balance == 50.0  # own pool
    for pair in agent.pairs:
        assert agent.engines[pair].tradable is True


def test_unfunded_quote_pool_seeds_zero_but_stays_sellable():
    """No USDC held → the USDC engine gets 0 balance (sizer refuses entries)
    but remains tradable so held inventory can still exit."""
    agent = _mixed_quote_agent({"ZUSD": 200.0})
    agent.engines["ETH/USDC"].position.size = 0.5
    agent.engines["ETH/USDC"].position.avg_entry = 2800.0
    agent._set_engine_balances(per_pair_usd=999.0)
    eth = agent.engines["ETH/USDC"]
    assert eth.balance == 0.0
    assert eth.tradable is True
    # Entry sizing collapses to zero without funds
    assert eth.sizer.calculate(0.9, eth.balance, 3000.0, "ETH/USDC") == 0.0


def test_emptied_usd_pool_is_not_a_drawdown():
    """A resumed engine whose quote cash has left the account lost nothing.

    This used to keep the snapshot peak over $0 of cash. That is a 100%
    drawdown on a flat engine: the breaker armed on the first tick and
    stayed armed after the cash came back.
    """
    agent = object.__new__(HydraAgent)
    agent.paper = False
    agent.initial_balance = 100.0
    agent.balance_stream = _NullBalanceStream()
    agent._cached_balance = {"XXBT": 0.01}
    agent.pairs = ["BTC/USD"]
    eng = HydraEngine(initial_balance=100.0, asset="BTC/USD")
    for i in range(60):
        eng.ingest_candle(
            {
                "open": 63000.0,
                "high": 63000.0,
                "low": 63000.0,
                "close": 63000.0,
                "volume": 1.0,
                "timestamp": 1_700_000_000 + i * 3600,
            }
        )
    eng.balance = 5000.0
    eng.peak_equity = 5000.0
    eng.initial_balance = 5000.0
    agent.engines = {"BTC/USD": eng}
    agent._set_engine_balances(per_pair_usd=100.0)
    assert eng.balance == 0.0
    assert eng.peak_equity == 0.0
    eng.tick()

    agent._cached_balance = {"ZUSD": 3000.0}
    agent._set_engine_balances(per_pair_usd=3000.0)
    assert eng.balance == 3000.0
    assert eng.peak_equity == 3000.0
    eng.tick()


def test_restart_with_unchanged_cash_keeps_a_real_drawdown():
    """PR-B B3: a restart must not erase a loss. With no cash moving, the
    peak stays exactly where it was."""
    agent = object.__new__(HydraAgent)
    agent.paper = False
    agent.initial_balance = 100.0
    agent.balance_stream = _NullBalanceStream()
    agent._cached_balance = {"ZUSD": 4400.0}
    agent.pairs = ["BTC/USD"]
    eng = HydraEngine(initial_balance=100.0, asset="BTC/USD")
    eng.prices = [63000.0]
    eng.balance = 4400.0  # lost 12% trading; flat
    eng.peak_equity = 5000.0
    agent.engines = {"BTC/USD": eng}
    agent._set_engine_balances(per_pair_usd=4400.0)
    assert eng.balance == 4400.0
    assert eng.peak_equity == pytest.approx(5000.0)


def test_get_real_quote_balance_error_envelope_fails_open():
    """A truthy `{error: ...}` free-balance payload is not $0 cash."""
    agent = object.__new__(HydraAgent)
    agent.paper = False
    agent.balance_stream = _NullBalanceStream()
    agent._cached_free_balance = {"error": "EAPI:Invalid key"}
    agent._cached_balance = {"ZUSD": 90.0}
    assert agent._get_real_quote_balance("USD") == 90.0


def _spend_agent(stream):
    agent = object.__new__(HydraAgent)
    agent.paper = False
    agent.engines = {}
    agent.balance_stream = stream
    return agent


def test_fully_locked_free_balance_spends_zero_equity_stays_gross():
    """Hold covers the whole gross. Spend path is 0; equity still sees gross.

    The sizer must refuse the buy. Drawdown/equity keep the locked funds.
    """
    from hydra_streams import BalanceStream

    bs = BalanceStream()
    bs._on_message(
        {
            "channel": "balances",
            "type": "snapshot",
            "data": [
                {
                    "asset": "USD",
                    "balance": 100.0,
                    "hold_trade": 100.0,
                    "asset_class": "currency",
                }
            ],
        }
    )
    bs.health_status = lambda: (True, "")
    agent = _spend_agent(bs)
    agent._cached_balance = {"ZUSD": 100.0}
    agent._cached_free_balance = {"ZUSD": 0.0}
    assert bs.latest_balances()["USD"] == 100.0
    assert bs.latest_free_balances() == {"USD": 0.0}
    assert agent._get_real_quote_balance("USD") == 0.0
    equity = agent._compute_balance_usd(agent._cached_balance)
    assert equity["total_usd"] == 100.0
    assert equity["tradable_usd"] == 100.0
    eng = HydraEngine(initial_balance=100.0, asset="BTC/USD")
    assert (
        eng.sizer.calculate(
            0.9,
            agent._get_real_quote_balance("USD"),
            60000.0,
            "BTC/USD",
        )
        == 0.0
    )


def test_cached_explicit_zero_free_does_not_fall_open():
    """Startup REST cache: asset present with free 0 is not missing data."""
    agent = _spend_agent(_NullBalanceStream())
    agent._cached_free_balance = {"ZUSD": 0.0}
    agent._cached_balance = {"ZUSD": 80.0}
    assert agent._get_real_quote_balance("USD") == 0.0
    assert agent._compute_balance_usd(agent._cached_balance)["total_usd"] == 80.0


def test_empty_free_map_after_successful_read_is_not_gross():
    """Empty free map because everything is on hold must not size against gross."""

    class _Stream:
        healthy = True

        def latest_free_balances(self):
            return {}

        def latest_balances(self):
            return {"USD": 100.0}

    stream = _Stream()
    agent = _spend_agent(stream)
    agent._cached_balance = {"ZUSD": 100.0}
    agent._cached_free_balance = None
    assert agent._get_real_quote_balance("USD") == 0.0
    assert agent._compute_balance_usd(stream.latest_balances())["total_usd"] == 100.0


def test_unknown_free_balance_falls_open_to_gross():
    """No free payload yet: spend the gross view (pre-v2.32 fail-open)."""

    class _Stream:
        healthy = True

        def latest_free_balances(self):
            return None

        def latest_balances(self):
            return {"USD": 40.0}

    agent = _spend_agent(_Stream())
    agent._cached_balance = {"ZUSD": 1.0}
    agent._cached_free_balance = None
    assert agent._get_real_quote_balance("USD") == 40.0


def test_resume_keeps_cash_for_open_position_and_seeds_flat():
    """Restored inventory keeps its cash. Flat books still get a seed.

    Free quote already excludes the resting buy's hold, and that hold's
    remaining cash is still inside the free pool. The flat engine is
    seeded from what is left, not from free/N of the whole pool.
    """
    agent = _mixed_quote_agent({"ZUSD": 90.0, "USDC": 50.0})
    sol = agent.engines["SOL/USD"]
    sol.balance = 60.0
    sol.position.size = 0.2
    sol.position.avg_entry = 150.0
    sol.peak_equity = 500.0
    agent.engines["BTC/USD"].balance = 999.0
    agent.engines["ETH/USDC"].balance = 7.0
    agent.order_journal = []
    agent._set_engine_balances(9999.0)
    assert sol.balance == 60.0
    assert sol.peak_equity == 500.0
    assert agent.engines["BTC/USD"].balance == pytest.approx(30.0)
    assert agent.engines["ETH/USDC"].balance == pytest.approx(50.0)
    assert agent.engines["BTC/USD"].tradable is True


def test_resume_keeps_cash_for_placed_order_without_position():
    """A working order locks the book even if the position is already flat."""
    agent = _mixed_quote_agent({"ZUSD": 90.0, "USDC": 30.0})
    btc = agent.engines["BTC/USD"]
    btc.balance = 10.0
    btc.position.size = 0.0
    agent.engines["SOL/USD"].balance = 999.0
    agent.order_journal = [
        {
            "pair": "btc/usd",
            "side": "BUY",
            "lifecycle": {"state": "PLACED"},
        }
    ]
    agent._set_engine_balances(9999.0)
    assert btc.balance == 10.0
    assert agent.engines["SOL/USD"].balance == pytest.approx(80.0)
    assert agent.engines["ETH/USDC"].balance == pytest.approx(30.0)


def _usd_agent(cash_by_pair, pool, restored=None, paper=False):
    """Flat USD engines whose cash came from a snapshot (``restored``)."""
    agent = object.__new__(HydraAgent)
    agent.paper = paper
    agent.initial_balance = 3000.0
    agent.balance_stream = _NullBalanceStream()
    agent._cached_balance = {"ZUSD": pool}
    agent.pairs = list(cash_by_pair)
    agent.engines = {}
    for pair, cash in cash_by_pair.items():
        eng = HydraEngine(initial_balance=1000.0, asset=pair)
        eng.prices = [100.0]
        eng.balance = cash
        eng.peak_equity = cash
        agent.engines[pair] = eng
    agent._snapshot_restored_pairs = set(cash_by_pair if restored is None else restored)
    return agent


def _cash(agent):
    return {p: round(e.balance, 6) for p, e in agent.engines.items()}


def test_a_restart_keeps_each_restored_flat_books_cash():
    """An engine that banked gains while its siblings sat flat keeps them.

    The equal re-split gave each engine 1100, which moved BTC's gains to the
    others at every restart.
    """
    agent = _usd_agent({"BTC/USD": 1300.0, "ETH/USD": 1000.0, "ZEC/USD": 1000.0}, 3300.0)
    agent._set_engine_balances(per_pair_usd=1100.0)
    assert _cash(agent) == {"BTC/USD": 1300.0, "ETH/USD": 1000.0, "ZEC/USD": 1000.0}
    btc = agent.engines["BTC/USD"]
    assert btc.peak_equity == pytest.approx(1300.0)
    assert btc.balance == pytest.approx(btc.peak_equity)  # no fake drawdown


def test_the_real_pool_still_sets_the_total():
    books = {"BTC/USD": 1300.0, "ETH/USD": 1000.0, "ZEC/USD": 1000.0}
    deposit = _usd_agent(books, 3600.0)  # +300 is shared equally
    deposit._set_engine_balances(per_pair_usd=1200.0)
    assert _cash(deposit) == {"BTC/USD": 1400.0, "ETH/USD": 1100.0, "ZEC/USD": 1100.0}
    shortfall = _usd_agent(books, 2970.0)  # 10% less shrinks every book by 10%
    shortfall._set_engine_balances(per_pair_usd=990.0)
    assert _cash(shortfall) == {"BTC/USD": 1170.0, "ETH/USD": 900.0, "ZEC/USD": 900.0}


def test_paper_resume_keeps_its_books():
    """Paper has no exchange balance: the restored books are the truth, so a
    resume no longer resets every flat book to the constructor split."""
    books = {"BTC/USD": 1300.0, "ETH/USD": 950.0, "ZEC/USD": 1000.0}
    agent = _usd_agent(books, 0.0, restored=["BTC/USD", "ETH/USD"], paper=True)
    agent._set_engine_balances(per_pair_usd=1000.0)
    assert _cash(agent) == {"BTC/USD": 1300.0, "ETH/USD": 950.0, "ZEC/USD": 1000.0}


def test_filled_journal_row_does_not_lock_resume_cash():
    agent = _mixed_quote_agent({"ZUSD": 90.0})
    agent.engines["SOL/USD"].balance = 999.0
    agent.engines["BTC/USD"].balance = 999.0
    agent.order_journal = [
        {
            "pair": "SOL/USD",
            "lifecycle": {"state": "FILLED"},
        }
    ]
    agent._set_engine_balances(9999.0)
    assert agent.engines["SOL/USD"].balance == pytest.approx(45.0)
    assert agent.engines["BTC/USD"].balance == pytest.approx(45.0)
