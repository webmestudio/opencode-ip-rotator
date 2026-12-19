import os
import unittest
from unittest.mock import MagicMock, patch

import rotator
from services import proxy_pool


class WarpStatusParsingTests(unittest.TestCase):
    def _status(self, output):
        res = MagicMock(returncode=0, stdout=output, stderr="")
        with patch("rotator.get_warp_bin", return_value="warp-cli"), \
             patch("rotator.shutil.which", return_value="warp-cli"), \
             patch("rotator.subprocess.run", return_value=res):
            return rotator._read_warp_status()

    def test_connected_status_text(self):
        self.assertTrue(self._status("Status update: Connected\n"))

    def test_disconnected_not_confused_by_substring(self):
        self.assertFalse(self._status("Status update: Disconnected\n"))

    def test_unable_without_registration(self):
        self.assertFalse(
            self._status("Status update: Unable\nReason: Registration Missing\n")
        )

    def test_missing_cli_returns_none(self):
        with patch("rotator.get_warp_bin", return_value="warp-cli"), \
             patch("rotator.shutil.which", return_value=None), \
             patch("rotator.os.path.exists", return_value=False):
            self.assertIsNone(rotator._read_warp_status())


class WarpProxyUsabilityTests(unittest.TestCase):
    def _usable(self, connect_code, connected_state):
        sock = MagicMock()
        sock.__enter__.return_value.connect_ex.return_value = connect_code
        with patch("rotator.Path") as path_cls, \
             patch("rotator.socket.socket", return_value=sock), \
             patch("rotator.warp_cli_connected", return_value=connected_state):
            path_cls.return_value.exists.return_value = False
            return rotator.warp_proxy_usable(40000)

    def test_open_port_with_dead_tunnel_is_unusable(self):
        self.assertFalse(self._usable(0, False))

    def test_open_port_with_connected_tunnel_is_usable(self):
        self.assertTrue(self._usable(0, True))

    def test_closed_port_is_unusable(self):
        self.assertFalse(self._usable(111, True))


class ProxyPoolBypassTests(unittest.TestCase):
    def test_bypasses_listening_but_unhealthy_warp(self):
        sock = MagicMock()
        sock.__enter__.return_value.connect_ex.return_value = 0
        with patch.object(proxy_pool, "load_proxy_list"), \
             patch.object(proxy_pool, "_proxy_pool", []), \
             patch.object(proxy_pool, "_warn_throttled"), \
             patch.object(proxy_pool, "_warp_proxy_usable", return_value=False), \
             patch.object(proxy_pool, "Path") as path_cls, \
             patch.object(proxy_pool.socket, "socket", return_value=sock), \
             patch.dict(
                 os.environ,
                 {"CUSTOM_OUTBOUND_PROXY": "", "WARP_PROXY_PORT": "40000"},
             ):
            path_cls.return_value.exists.return_value = False
            self.assertIsNone(proxy_pool.get_next_outbound_proxy())


class LimitWatchdogTests(unittest.TestCase):
    def test_watchdog_logs_but_does_not_rotate(self):
        import main

        old_last = main._last_rate_limited
        old_count = main.metrics["rate_limited_requests"]
        try:
            main._last_rate_limited = old_count
            main.metrics["rate_limited_requests"] = old_count + 1
            with patch("rotator.rotate_warp") as mock_rotate:
                main.check_opencode_limit_and_rotate()
                mock_rotate.assert_not_called()
            self.assertEqual(main._last_rate_limited, old_count + 1)
        finally:
            main._last_rate_limited = old_last
            main.metrics["rate_limited_requests"] = old_count


if __name__ == "__main__":
    unittest.main()
