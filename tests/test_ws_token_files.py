"""Tests for WS token-file writing, including the dist/ sentinel gate
that keeps dev-only checkouts from materializing a stray dist/ dir, and
the per-port names that keep a Settings-started agent from overwriting
the dashboard's token (H2, v2.36.0).
"""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from hydra_ws_server import DashboardBroadcaster, token_file_names


class TokenFileWriteTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.root = Path(self.tmp)
        self._env = patch.dict(os.environ, {"HYDRA_WS_TOKEN_DIR": self.tmp})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        # Best-effort cleanup; don't fail tests on Windows file locks.
        try:
            import shutil

            shutil.rmtree(self.tmp, ignore_errors=True)
        except Exception:
            pass

    def _make_broadcaster(self, port=8765):
        # Avoid binding ports in the constructor — just exercise the
        # token-file writing branch directly.
        with patch.object(DashboardBroadcaster, "register_handler"):
            return DashboardBroadcaster(host="127.0.0.1", port=port)

    def _token(self, rel):
        return json.loads((self.root / rel).read_text())["token"]

    def test_writes_root_and_public(self):
        """Root files carry the local token; served files the browser token."""
        b = self._make_broadcaster()
        self.assertEqual(self._token("hydra_ws_token.json"), b.auth_token)
        self.assertEqual(self._token("dashboard/public/hydra_ws_token.json"), b.browser_token)
        self.assertNotEqual(b.auth_token, b.browser_token)

    def test_default_port_also_writes_its_per_port_file(self):
        b = self._make_broadcaster()
        self.assertEqual(self._token("hydra_ws_token_8765.json"), b.auth_token)
        self.assertEqual(self._token("dashboard/public/hydra_ws_token_8765.json"), b.browser_token)

    def test_dist_skipped_without_sentinel(self):
        # No dashboard/dist/index.html → dist/hydra_ws_token.json should NOT be
        # created (and the dist/ directory should not be materialized).
        self._make_broadcaster()
        self.assertFalse((self.root / "dashboard/dist/hydra_ws_token.json").exists())
        self.assertFalse((self.root / "dashboard/dist").exists())

    def test_dist_written_when_sentinel_present(self):
        # Simulate a built dashboard by creating dist/index.html first.
        (self.root / "dashboard/dist").mkdir(parents=True, exist_ok=True)
        (self.root / "dashboard/dist/index.html").write_text("<html></html>")
        b = self._make_broadcaster()
        self.assertEqual(self._token("dashboard/dist/hydra_ws_token.json"), b.browser_token)

    def test_served_files_never_carry_the_local_token(self):
        # The files a web server can hand to anyone hold only the browser
        # token; the local (file-access) token stays in the repo root.
        (self.root / "dashboard/dist").mkdir(parents=True, exist_ok=True)
        (self.root / "dashboard/dist/index.html").write_text("<html></html>")
        b = self._make_broadcaster()
        for p in ("dashboard/public/hydra_ws_token.json", "dashboard/dist/hydra_ws_token.json"):
            self.assertEqual(self._token(p), b.browser_token, p)
            self.assertNotIn(b.auth_token, (self.root / p).read_text())
        self.assertEqual(self._token("hydra_ws_token.json"), b.auth_token)


class PerPortTokenTests(unittest.TestCase):
    """H2: a second agent on another port leaves the default token alone."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.root = Path(self.tmp)
        self._env = patch.dict(os.environ, {"HYDRA_WS_TOKEN_DIR": self.tmp})
        self._env.start()

    def tearDown(self):
        self._env.stop()
        import shutil

        shutil.rmtree(self.tmp, ignore_errors=True)

    def _make(self, port):
        with patch.object(DashboardBroadcaster, "register_handler"):
            return DashboardBroadcaster(host="127.0.0.1", port=port)

    def test_names(self):
        self.assertEqual(
            token_file_names(8765), ("hydra_ws_token_8765.json", "hydra_ws_token.json")
        )
        self.assertEqual(token_file_names(8766), ("hydra_ws_token_8766.json",))

    def test_child_does_not_overwrite_parent_token(self):
        parent = self._make(8765)
        child = self._make(8766)
        self.assertNotEqual(parent.auth_token, child.auth_token)
        body = json.loads((self.root / "hydra_ws_token.json").read_text())
        self.assertEqual(body["token"], parent.auth_token)
        body = json.loads((self.root / "dashboard/public/hydra_ws_token.json").read_text())
        self.assertEqual(body["token"], parent.browser_token)
        body = json.loads((self.root / "dashboard/public/hydra_ws_token_8766.json").read_text())
        self.assertEqual(body["token"], child.browser_token)

    def test_child_removes_only_its_own_files_on_stop(self):
        parent = self._make(8765)
        child = self._make(8766)
        child.stop()
        self.assertFalse((self.root / "dashboard/public/hydra_ws_token_8766.json").exists())
        body = json.loads((self.root / "dashboard/public/hydra_ws_token.json").read_text())
        self.assertEqual(body["token"], parent.browser_token)
        self.assertFalse((self.root / "hydra_ws_token_8766.json").exists())


if __name__ == "__main__":
    unittest.main()
