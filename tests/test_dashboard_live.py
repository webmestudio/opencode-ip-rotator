import json
import unittest
from unittest.mock import AsyncMock, patch

import routes.system as system


class _FakeRequest:
    """Minimal Request stand-in for the SSE generator."""

    def __init__(self, disconnect_after=1):
        self.calls = 0
        self.disconnect_after = disconnect_after

    async def is_disconnected(self):
        self.calls += 1
        return self.calls > self.disconnect_after


class DashboardCacheTests(unittest.TestCase):
    def setUp(self):
        self._reset_cache()
        self.addCleanup(self._reset_cache)
        p1 = patch.object(system, "_configured_probe_proxy", return_value=None)
        p2 = patch.object(system, "is_warp_enabled", return_value=True)
        p1.start()
        p2.start()
        self.addCleanup(p1.stop)
        self.addCleanup(p2.stop)

    @staticmethod
    def _reset_cache():
        with system._ip_cache_lock:
            system._ip_cache.update({"ip": None, "loc": {}, "ts": 0.0})

    def test_caches_ip_and_location_between_ticks(self):
        with patch.object(
            system, "get_egress_ip", return_value="1.1.1.1"
        ) as probe, patch.object(
            system, "get_ip_location", return_value={"country": "X"}
        ) as location, patch.object(
            system.rotator, "_current_ip", None
        ):
            first = system._get_ip_and_location()
            second = system._get_ip_and_location()

        self.assertEqual(first, second)
        probe.assert_called_once()
        location.assert_called_once()

    def test_cache_invalidated_when_rotator_ip_changes(self):
        with patch.object(
            system, "get_egress_ip", return_value="1.1.1.1"
        ), patch.object(
            system, "get_ip_location", side_effect=lambda ip: {"country": ip}
        ), patch.object(
            system.rotator, "_current_ip", "1.1.1.1"
        ):
            first = system._get_ip_and_location()

        with patch.object(
            system, "get_egress_ip", return_value="1.1.1.1"
        ), patch.object(
            system, "get_ip_location", side_effect=lambda ip: {"country": ip}
        ), patch.object(
            system.rotator, "_current_ip", "2.2.2.2"
        ):
            second = system._get_ip_and_location()

        self.assertEqual(first[0], "1.1.1.1")
        self.assertEqual(second[0], "2.2.2.2")
        self.assertEqual(second[1], {"country": "2.2.2.2"})


class FastWarpStatusTests(unittest.TestCase):
    def test_uses_in_process_rotator_without_http(self):
        with patch.object(
            system.rotator, "_http_server_started", True
        ), patch.object(
            system.rotator, "rotation_count", 9
        ), patch.object(
            system.rotator, "_current_ip", "3.3.3.3"
        ), patch.object(
            system,
            "_get_warp_status",
            side_effect=AssertionError("HTTP probe should not be used"),
        ):
            status = system._fast_warp_status()

        self.assertEqual(status["rotations"], 9)
        self.assertEqual(status["current_ip"], "3.3.3.3")

    def test_uses_http_when_rotator_is_not_in_process(self):
        with patch.object(
            system.rotator, "_http_server_started", False
        ), patch.object(
            system, "_get_warp_status", return_value={"rotations": 2}
        ) as probe:
            status = system._fast_warp_status()

        self.assertEqual(status, {"rotations": 2})
        probe.assert_called_once()


class DashboardEventStreamTests(unittest.IsolatedAsyncioTestCase):
    async def test_streams_json_frames(self):
        request = _FakeRequest(disconnect_after=1)
        with patch.object(
            system,
            "_dashboard_payload",
            new=AsyncMock(return_value={"total_requests": 1}),
        ), patch.object(system, "_DASHBOARD_STREAM_INTERVAL", 0.01):
            response = await system.dashboard_events(request)
            chunks = []
            async for chunk in response.body_iterator:
                chunks.append(chunk)

        self.assertEqual(len(chunks), 1)
        self.assertTrue(chunks[0].startswith("data: "))
        self.assertTrue(chunks[0].endswith("\n\n"))
        payload = json.loads(chunks[0][len("data: "):].strip())
        self.assertEqual(payload, {"total_requests": 1})


if __name__ == "__main__":
    unittest.main()
