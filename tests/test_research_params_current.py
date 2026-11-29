"""T30A — research_params_current handler returns the tunable param schema."""

import os
import sys
import unittest

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from tests.test_research_ws import _MockBroadcaster  # reuse existing fake


class ResearchParamsCurrentHandler(unittest.TestCase):
    def setUp(self):
        import tempfile

        from hydra_backtest_server import BacktestWorkerPool, mount_backtest_routes
        from hydra_experiments import ExperimentStore

        self._tmp = tempfile.TemporaryDirectory()
        self.bcaster = _MockBroadcaster()
        self.pool = BacktestWorkerPool(
            store=ExperimentStore(self._tmp.name),
            max_workers=1,
            queue_depth=2,
        )
        mount_backtest_routes(self.bcaster, self.pool)

    def tearDown(self):
        self.pool.shutdown(timeout=2.0)
        self._tmp.cleanup()

    def test_returns_param_bounds_schema(self):
        from hydra_tuner import PARAM_BOUNDS

        reply = self.bcaster.handlers["research_params_current"]({"pair": "BTC/USD"})
        self.assertTrue(reply["success"], reply.get("error"))
        self.assertEqual(reply["pair"], "BTC/USD")
        schema = reply["data"]
        # Verify bounds match hydra_tuner.PARAM_BOUNDS dynamically.
        self.assertIn("momentum_rsi_upper", schema)
        lo, hi = PARAM_BOUNDS["momentum_rsi_upper"]
        self.assertEqual(schema["momentum_rsi_upper"]["min"], lo)
        self.assertEqual(schema["momentum_rsi_upper"]["max"], hi)
        self.assertIn("current", schema["momentum_rsi_upper"])
        self.assertIn("step", schema["momentum_rsi_upper"])

    def test_default_pair_fallback(self):
        """No pair param → uses BTC/USD default."""
        reply = self.bcaster.handlers["research_params_current"]({})
        self.assertTrue(reply["success"])
        self.assertEqual(reply["pair"], "BTC/USD")


if __name__ == "__main__":
    unittest.main()
