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
        b = self._make_broadcaster()
        for p in ("hydra_ws_token.json", "dashboard/public/hydra_ws_token.json"):
            self.assertTrue((self.root / p).exists(), f"{p} should be written")
            self.assertEqual(self._token(p), b.auth_token)

    def test_default_port_also_writes_its_per_port_file(self):
        b = self._make_broadcaster()
        for p in ("hydra_ws_token_8765.json", "dashboard/public/hydra_ws_token_8765.json"):
            self.assertEqual(self._token(p), b.auth_token)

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
        self.assertEqual(self._token("dashboard/dist/hydra_ws_token.json"), b.auth_token)

    def test_dist_token_matches_root_token(self):
        # When sentinel is present, all three files must carry the same token.
        (self.root / "dashboard/dist").mkdir(parents=True, exist_ok=True)
        (self.root / "dashboard/dist/index.html").write_text("<html></html>")
        b = self._make_broadcaster()
        for p in (
            "hydra_ws_token.json",
            "dashboard/public/hydra_ws_token.json",
            "dashboard/dist/hydra_ws_token.json",
        ):
            self.assertEqual(self._token(p), b.auth_token, f"{p} drifted from auth_token")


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
        for rel in ("hydra_ws_token.json", "dashboard/public/hydra_ws_token.json"):
            body = json.loads((self.root / rel).read_text())
            self.assertEqual(body["token"], parent.auth_token, rel)
        body = json.loads((self.root / "dashboard/public/hydra_ws_token_8766.json").read_text())
        self.assertEqual(body["token"], child.auth_token)

    def test_child_removes_only_its_own_files_on_stop(self):
        parent = self._make(8765)
        child = self._make(8766)
        child.stop()
        self.assertFalse((self.root / "dashboard/public/hydra_ws_token_8766.json").exists())
        body = json.loads((self.root / "dashboard/public/hydra_ws_token.json").read_text())
        self.assertEqual(body["token"], parent.auth_token)


if __name__ == "__main__":
    unittest.main()
