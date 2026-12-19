import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi.testclient import TestClient

import core.settings as settings
import rotator
import routes.system as system
from server import app
from services import proxy_pool


class EgressSettingsTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.settings_file = Path(self._tmp.name) / "settings.json"
        self.proxy_file = Path(self._tmp.name) / "proxies.txt"

        p1 = patch.object(settings, "SETTINGS_FILE", self.settings_file)
        p2 = patch.object(rotator, "SETTINGS_FILE", self.settings_file)
        p3 = patch.object(proxy_pool, "PROXY_LIST_FILE", self.proxy_file)
        p1.start()
        p2.start()
        p3.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)
        self.addCleanup(p3.stop)

        env_patch = patch.dict(
            os.environ,
            {"EGRESS_MODE": "", "WARP_ENABLED": "", "PROXY_LIST": "", "CUSTOM_OUTBOUND_PROXY": ""},
            clear=False,
        )
        env_patch.start()
        self.addCleanup(env_patch.stop)

        settings.reset_runtime_mode()
        self.addCleanup(settings.reset_runtime_mode)
        with proxy_pool._proxy_lock:
            proxy_pool._proxy_pool = []
            proxy_pool._proxy_index = 0
            proxy_pool._last_proxy_mtimes = {}
            proxy_pool._proxy_list_loaded = False

    def test_defaults_to_auto(self):
        self.assertEqual(settings.get_egress_mode(), "auto")
        self.assertTrue(settings.is_warp_enabled())

    def test_env_warp_enabled_false_selects_no_warp(self):
        with patch.dict(os.environ, {"WARP_ENABLED": "0"}):
            self.assertEqual(settings.get_egress_mode(), "no-warp")
            self.assertFalse(settings.is_warp_enabled())

    def test_env_egress_mode_overrides_file(self):
        self.settings_file.write_text(json.dumps({"egress_mode": "no-warp"}), encoding="utf-8")
        with patch.dict(os.environ, {"EGRESS_MODE": "direct"}):
            self.assertEqual(settings.get_egress_mode(), "direct")

    def test_set_egress_mode_persists_to_disk(self):
        self.assertEqual(settings.set_egress_mode("no-warp"), "no-warp")
        saved = json.loads(self.settings_file.read_text(encoding="utf-8"))
        self.assertEqual(saved["egress_mode"], "no-warp")

        settings.reset_runtime_mode()
        self.assertEqual(settings.get_egress_mode(), "no-warp")

    def test_invalid_mode_raises(self):
        with self.assertRaises(ValueError):
            settings.set_egress_mode("banana")

    def test_proxy_pool_skips_warp_in_no_warp_mode(self):
        settings.set_egress_mode("no-warp")
        with patch.object(proxy_pool, "_warp_proxy_usable", return_value=True) as usable:
            self.assertIsNone(proxy_pool.get_next_outbound_proxy())
            usable.assert_not_called()

    def test_proxy_pool_uses_proxies_in_no_warp_mode(self):
        self.proxy_file.write_text("http://1.2.3.4:8080\n", encoding="utf-8")
        settings.set_egress_mode("no-warp")
        self.assertEqual(
            proxy_pool.get_next_outbound_proxy(),
            {"http": "http://1.2.3.4:8080", "https": "http://1.2.3.4:8080"},
        )

    def test_proxy_pool_bypasses_everything_in_direct_mode(self):
        self.proxy_file.write_text("http://1.2.3.4:8080\n", encoding="utf-8")
        settings.set_egress_mode("direct")
        self.assertIsNone(proxy_pool.get_next_outbound_proxy())

    def test_rotator_skips_warp_when_disabled(self):
        settings.set_egress_mode("no-warp")
        with patch.object(rotator.subprocess, "run") as run_mock:
            self.assertIsNone(rotator.get_warp_local_proxy())
            self.assertFalse(rotator.ensure_warp_connected())
            rotator._cleanup_warp()
            run_mock.assert_not_called()

    def test_settings_api_roundtrip_and_validation(self):
        client = TestClient(app)
        resp = client.get("/settings")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["egress_mode"], "auto")

        resp = client.put("/settings", json={"egress_mode": "no-warp"})
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.json()["egress_mode"], "no-warp")
        self.assertFalse(resp.json()["warp_enabled"])

        resp = client.put("/settings", json={"egress_mode": "invalid"})
        self.assertEqual(resp.status_code, 400)


class DashboardDisabledModeTests(unittest.IsolatedAsyncioTestCase):
    async def test_dashboard_reports_disabled_when_warp_off(self):
        with patch.object(system, "get_egress_mode", return_value="no-warp"), patch.object(
            system, "_get_ip_and_location", return_value=("203.0.113.10", {})
        ), patch.object(
            system, "get_discovered_models", return_value=[]
        ), patch.object(
            system, "load_all_usage", return_value={}
        ), patch.object(
            system, "get_recent_ips", return_value=[]
        ), patch.object(
            system, "_fast_warp_status", side_effect=AssertionError("should not probe warp")
        ):
            stats = await system.dashboard_stats()

        self.assertEqual(stats["egress_mode"], "no-warp")
        self.assertFalse(stats["warp_enabled"])
        self.assertEqual(stats["rotator_status"], "disabled")
        self.assertIsNone(stats["rotation_count"])


if __name__ == "__main__":
    unittest.main()
