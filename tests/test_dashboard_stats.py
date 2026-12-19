import unittest
from unittest.mock import patch

import routes.system as system


class DashboardStatsRotationTests(unittest.IsolatedAsyncioTestCase):
    """Regression tests for the WARP rotation counter shown on /dashboard.

    Native runs expose the rotator on 127.0.0.1:8001 while WARP_ROTATOR_URL
    defaults to the Docker service name, so the dashboard must fall back to
    localhost and to the in-process counter instead of showing "—".
    """

    async def _stats(self, warp_status, rotations, http_started):
        with patch.object(
            system, "get_egress_mode", return_value="auto"
        ), patch.object(
            system, "_get_ip_and_location", return_value=("1.2.3.4", {})
        ), patch.object(
            system, "_get_warp_status", return_value=warp_status
        ), patch.object(
            system, "get_discovered_models", return_value=[]
        ), patch.object(
            system, "load_all_usage", return_value={}
        ), patch.object(
            system, "get_recent_ips", return_value=[]
        ), patch.object(
            system.rotator, "rotation_count", rotations
        ), patch.object(
            system.rotator, "_http_server_started", http_started
        ):
            return await system.dashboard_stats()

    async def test_prefers_rotator_http_status(self):
        stats = await self._stats(
            {"rotations": 40, "current_ip": "104.28.218.135"}, 3, False
        )
        self.assertEqual(stats["rotation_count"], 40)
        self.assertEqual(stats["rotator_status"], "online")
        self.assertEqual(stats["warp_reported_ip"], "104.28.218.135")

    async def test_falls_back_to_in_process_counter(self):
        stats = await self._stats(None, 7, True)
        self.assertEqual(stats["rotation_count"], 7)
        self.assertEqual(stats["rotator_status"], "online")

    async def test_fresh_native_rotator_reports_zero_not_null(self):
        stats = await self._stats(None, 0, True)
        self.assertEqual(stats["rotation_count"], 0)
        self.assertEqual(stats["rotator_status"], "online")

    async def test_reports_unavailable_without_any_rotator(self):
        stats = await self._stats(None, 0, False)
        self.assertIsNone(stats["rotation_count"])
        self.assertEqual(stats["rotator_status"], "unavailable")


if __name__ == "__main__":
    unittest.main()
