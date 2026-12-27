"""Read-only heartbeat status surface — TDD for Phase-1 dashboard wiring.

Invariant: this module never places orders. Grep-guard + behavioral tests.
"""

from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path

import hydra_heartbeat_surface as hbs


class TestStatusPathContract(unittest.TestCase):
    def test_pair_filename_uses_underscore_asset(self):
        self.assertEqual(hbs.pair_status_filename("BTC/USD"), "heartbeat_status_BTC_USD.json")
        self.assertEqual(hbs.pair_status_filename("ETH/USD"), "heartbeat_status_ETH_USD.json")

    def test_resolve_generic_status_file_to_pair_named(self):
        """Generic heartbeat_status.json must resolve to Hydra/S3 pair name."""
        p = hbs.resolve_status_path("data/heartbeat_status.json", "BTC/USD")
        self.assertEqual(p.name, "heartbeat_status_BTC_USD.json")
        self.assertEqual(p.parent, Path("data"))

    def test_explicit_pair_path_passes_through(self):
        raw = "heartbeat/data/heartbeat_status_BTC_USD.json"
        self.assertEqual(hbs.resolve_status_path(raw, "BTC/USD"), Path(raw))


class TestReadStatusSemantics(unittest.TestCase):
    def setUp(self):
        self._dir = Path(os.environ.get("TEMP", ".")) / f"hydra_hb_t_{os.getpid()}"
        self._dir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        for f in self._dir.glob("*"):
            try:
                f.unlink()
            except OSError:
                pass
        try:
            self._dir.rmdir()
        except OSError:
            pass

    def _write(self, name, payload):
        path = self._dir / name
        path.write_text(json.dumps(payload), encoding="utf-8")
        return path

    def test_missing_is_no_opinion(self):
        out = hbs.read_status(self._dir / "nope.json", now=1000.0)
        self.assertEqual(out["status"], "no_opinion")
        self.assertEqual(out["why"], "missing")
        self.assertIsNone(out.get("p_up"))

    def test_tainted_is_no_opinion(self):
        path = self._write(
            "heartbeat_status_BTC_USD.json",
            {
                "pair": "BTC/USD",
                "p_up": 0.9,
                "ts": 999.0,
                "tainted": True,
            },
        )
        out = hbs.read_status(path, now=1000.0)
        self.assertEqual(out["status"], "no_opinion")
        self.assertEqual(out["why"], "tainted")

    def test_stale_is_no_opinion(self):
        path = self._write(
            "heartbeat_status_BTC_USD.json",
            {
                "pair": "BTC/USD",
                "p_up": 0.8,
                "ts": 100.0,
                "tainted": False,
            },
        )
        out = hbs.read_status(path, now=1000.0, stale_s=300.0)
        self.assertEqual(out["status"], "no_opinion")
        self.assertEqual(out["why"], "stale")

    def test_never_emits_half_as_missing_default(self):
        """Missing/stale/tainted must not fabricate p_up=0.5."""
        for why in ("missing", "tainted", "stale"):
            if why == "missing":
                out = hbs.read_status(self._dir / "x.json", now=1.0)
            elif why == "tainted":
                p = self._write("t.json", {"p_up": 0.5, "ts": 1.0, "tainted": True})
                out = hbs.read_status(p, now=1.0)
            else:
                p = self._write("s.json", {"p_up": 0.5, "ts": 0.0, "tainted": False})
                out = hbs.read_status(p, now=1000.0, stale_s=10)
            self.assertNotEqual(out.get("p_up"), 0.5, f"fabricated 0.5 for {why}: {out}")


class TestHeartbeatSurface(unittest.TestCase):
    def setUp(self):
        self._dir = Path(os.environ.get("TEMP", ".")) / f"hydra_hbs_{os.getpid()}"
        self._dir.mkdir(parents=True, exist_ok=True)
        os.environ.pop("HYDRA_HEARTBEAT_SURFACE", None)
        os.environ.pop("HYDRA_S3_HEARTBEAT_STATUS_DIR", None)

    def tearDown(self):
        os.environ.pop("HYDRA_HEARTBEAT_SURFACE", None)
        os.environ.pop("HYDRA_S3_HEARTBEAT_STATUS_DIR", None)
        for f in self._dir.glob("*"):
            try:
                f.unlink()
            except OSError:
                pass
        try:
            self._dir.rmdir()
        except OSError:
            pass

    def test_kill_switch_removes_block(self):
        os.environ["HYDRA_HEARTBEAT_SURFACE"] = "0"
        surf = hbs.HeartbeatSurface(["BTC/USD"], status_dir=str(self._dir))
        self.assertEqual(surf.indicator_block("BTC/USD"), {})

    def test_usdc_engine_reads_usd_status_file(self):
        (self._dir / "heartbeat_status_BTC_USD.json").write_text(
            json.dumps(
                {
                    "pair": "BTC/USD",
                    "tf": "1h",
                    "p_up": 0.64,
                    "L": 0.5,
                    "ts": time.time(),
                    "tainted": False,
                }
            ),
            encoding="utf-8",
        )
        surf = hbs.HeartbeatSurface(["BTC/USDC"], status_dir=str(self._dir))
        blk = surf.indicator_block("BTC/USDC")
        self.assertEqual(blk["status"], "ok")
        self.assertAlmostEqual(blk["p_up"], 0.64)
        self.assertTrue(str(blk["path"]).endswith("heartbeat_status_BTC_USD.json"))

    def test_tainted_exact_does_not_fall_through(self):
        """A tainted exact file is an integrity signal, not a miss."""
        (self._dir / "heartbeat_status_BTC_USDC.json").write_text(
            json.dumps(
                {
                    "pair": "BTC/USDC",
                    "p_up": 0.11,
                    "ts": time.time(),
                    "tainted": True,
                }
            ),
            encoding="utf-8",
        )
        (self._dir / "heartbeat_status_BTC_USD.json").write_text(
            json.dumps(
                {
                    "pair": "BTC/USD",
                    "p_up": 0.64,
                    "ts": time.time(),
                    "tainted": False,
                }
            ),
            encoding="utf-8",
        )
        surf = hbs.HeartbeatSurface(["BTC/USDC"], status_dir=str(self._dir))
        blk = surf.indicator_block("BTC/USDC")
        self.assertEqual(blk["why"], "tainted")
        self.assertIsNone(blk.get("p_up"))

    def test_sol_zec_still_readable_but_flagged_fail_asset(self):
        """SOL/ZEC flow classifier FAIL — surface marks asset class, still no order."""
        path = self._dir / "heartbeat_status_SOL_USD.json"
        path.write_text(
            json.dumps(
                {
                    "pair": "SOL/USD",
                    "p_up": 0.8,
                    "ts": time.time(),
                    "tainted": False,
                }
            ),
            encoding="utf-8",
        )
        surf = hbs.HeartbeatSurface(["SOL/USD"], status_dir=str(self._dir))
        blk = surf.indicator_block("SOL/USD")
        self.assertEqual(blk["status"], "ok")
        self.assertTrue(blk.get("flow_gate_fail"))

    def test_indicator_block_ok_and_history(self):
        path = self._dir / "heartbeat_status_BTC_USD.json"
        path.write_text(
            json.dumps(
                {
                    "pair": "BTC/USD",
                    "tf": "1h",
                    "p_up": 0.71,
                    "L": 0.9,
                    "ts": time.time(),
                    "tainted": False,
                    "candle_progress": 0.5,
                }
            ),
            encoding="utf-8",
        )
        surf = hbs.HeartbeatSurface(["BTC/USD"], status_dir=str(self._dir))
        blk = surf.indicator_block("BTC/USD")
        self.assertEqual(blk["status"], "ok")
        self.assertAlmostEqual(blk["p_up"], 0.71)
        self.assertTrue(blk["active"])
        # second poll appends history when p_up present
        blk2 = surf.indicator_block("BTC/USD")
        self.assertGreaterEqual(len(blk2.get("history") or []), 1)
        self.assertIn("p_up", blk2["history"][-1])


class TestNoOrderPathGuard(unittest.TestCase):
    def test_module_source_has_no_order_verbs(self):
        src = Path(hbs.__file__).read_text(encoding="utf-8").lower()
        for needle in (
            "order_buy",
            "order_sell",
            "krakencli",
            "place_order",
            "subprocess",
            "execute_signal",
            "add_order",
        ):
            self.assertNotIn(needle, src)
