import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from fastapi import HTTPException

from routes import proxies as proxy_routes
from services import proxy_pool


def _reset_pool_state():
    with proxy_pool._proxy_lock:
        proxy_pool._proxy_pool = []
        proxy_pool._proxy_index = 0
        proxy_pool._last_proxy_mtimes = {}
        proxy_pool._proxy_list_loaded = False


class ProxyManagementTestBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.proxy_file = Path(self._tmp.name) / "proxies.txt"
        patcher = patch.object(proxy_pool, "PROXY_LIST_FILE", self.proxy_file)
        patcher.start()
        self.addCleanup(patcher.stop)
        env_patcher = patch.dict(os.environ, {"PROXY_LIST": ""}, clear=False)
        env_patcher.start()
        self.addCleanup(env_patcher.stop)
        _reset_pool_state()
        self.addCleanup(_reset_pool_state)


class ProxyValidationTests(ProxyManagementTestBase):
    def test_normalizes_and_validates_supported_urls(self):
        self.assertEqual(
            proxy_pool.validate_proxy_url("1.2.3.4:8080"),
            "http://1.2.3.4:8080",
        )
        self.assertEqual(
            proxy_pool.validate_proxy_url("SOCKS5://user:pass@host:1080"),
            "socks5://user:pass@host:1080",
        )
        self.assertEqual(
            proxy_pool.validate_proxy_url("socks5h://host:1080"),
            "socks5h://host:1080",
        )

    def test_rejects_invalid_urls(self):
        for value in (
            "",
            "   ",
            "http://",
            "ftp://host:21",
            "http://host:99999",
            "http://host:8080/path",
            "http://host:8080?x=1",
            "http://host:8080 extra",
        ):
            with self.subTest(value=value):
                with self.assertRaises(proxy_pool.ProxyValidationError):
                    proxy_pool.validate_proxy_url(value)


class ProxyCrudTests(ProxyManagementTestBase):
    def test_add_list_update_delete_roundtrip(self):
        proxy, index = proxy_pool.add_proxy("1.2.3.4:8080")
        self.assertEqual((proxy, index), ("http://1.2.3.4:8080", 0))
        self.assertEqual(proxy_pool.list_managed_proxies(), ["http://1.2.3.4:8080"])
        self.assertEqual(
            proxy_pool.get_next_outbound_proxy(),
            {"http": "http://1.2.3.4:8080", "https": "http://1.2.3.4:8080"},
        )

        updated = proxy_pool.update_proxy(0, "socks5://user:pass@5.6.7.8:1080")
        self.assertEqual(updated, "socks5://user:pass@5.6.7.8:1080")
        self.assertEqual(proxy_pool.list_managed_proxies(), [updated])

        removed = proxy_pool.delete_proxy(0)
        self.assertEqual(removed, updated)
        self.assertEqual(proxy_pool.list_managed_proxies(), [])
        self.assertEqual(self.proxy_file.read_text(encoding="utf-8"), "")

    def test_duplicates_and_missing_indexes_are_rejected(self):
        proxy_pool.add_proxy("http://a.example:8080")
        proxy_pool.add_proxy("http://b.example:8080")

        with self.assertRaises(proxy_pool.DuplicateProxyError):
            proxy_pool.add_proxy("a.example:8080")
        with self.assertRaises(proxy_pool.DuplicateProxyError):
            proxy_pool.update_proxy(1, "http://a.example:8080")
        with self.assertRaises(proxy_pool.ProxyNotFoundError):
            proxy_pool.update_proxy(5, "http://c.example:8080")
        with self.assertRaises(proxy_pool.ProxyNotFoundError):
            proxy_pool.delete_proxy(-1)

    def test_comments_and_blank_lines_are_preserved(self):
        self.proxy_file.write_text(
            "# my proxies\n\nhttp://keep.example:8080\n", encoding="utf-8"
        )
        proxy_pool.add_proxy("new.example:8080")
        self.assertEqual(
            self.proxy_file.read_text(encoding="utf-8").splitlines(),
            [
                "# my proxies",
                "",
                "http://keep.example:8080",
                "http://new.example:8080",
            ],
        )
        proxy_pool.update_proxy(0, "socks5://edited.example:1080")
        self.assertEqual(
            self.proxy_file.read_text(encoding="utf-8").splitlines(),
            [
                "# my proxies",
                "",
                "socks5://edited.example:1080",
                "http://new.example:8080",
            ],
        )

    def test_import_reports_added_duplicates_and_invalid(self):
        self.proxy_file.write_text(
            "# header\nhttp://existing.example:8080\n", encoding="utf-8"
        )
        result = proxy_pool.import_proxies(
            text=(
                "# batch comment\n"
                "\n"
                "http://existing.example:8080\n"
                "socks5://new-one.example:1080\n"
                "bad proxy with spaces\n"
                "new-two.example:8080\n"
                "socks5://new-one.example:1080\n"
            )
        )
        self.assertEqual(
            result["added"],
            ["socks5://new-one.example:1080", "http://new-two.example:8080"],
        )
        self.assertEqual(result["duplicate_count"], 2)
        self.assertEqual(
            [item["value"] for item in result["invalid"]],
            ["bad proxy with spaces"],
        )
        self.assertEqual(
            proxy_pool.list_managed_proxies(),
            [
                "http://existing.example:8080",
                "socks5://new-one.example:1080",
                "http://new-two.example:8080",
            ],
        )
        self.assertTrue(
            self.proxy_file.read_text(encoding="utf-8").startswith("# header\n")
        )


class ProxyRouteTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.proxy_file = Path(self._tmp.name) / "proxies.txt"
        patcher = patch.object(proxy_pool, "PROXY_LIST_FILE", self.proxy_file)
        patcher.start()
        self.addCleanup(patcher.stop)
        env_patcher = patch.dict(os.environ, {"PROXY_LIST": ""}, clear=False)
        env_patcher.start()
        self.addCleanup(env_patcher.stop)
        _reset_pool_state()
        self.addCleanup(_reset_pool_state)

    async def test_crud_and_import_endpoints(self):
        payload = await proxy_routes.add_proxy(
            proxy_routes.ProxyPayload(proxy="1.2.3.4:8080")
        )
        self.assertEqual(payload["managed_count"], 1)
        self.assertEqual(payload["pool_size"], 1)
        self.assertEqual(payload["proxies"][0]["url"], "http://1.2.3.4:8080")

        with self.assertRaises(HTTPException) as ctx:
            await proxy_routes.add_proxy(
                proxy_routes.ProxyPayload(proxy="http://1.2.3.4:8080")
            )
        self.assertEqual(ctx.exception.status_code, 409)

        imported = await proxy_routes.import_proxies(
            proxy_routes.ProxyImportPayload(
                proxies=["socks5://5.6.7.8:1080", "not valid"]
            )
        )
        self.assertEqual(imported["managed_count"], 2)
        self.assertEqual(len(imported["added"]), 1)
        self.assertEqual(len(imported["invalid"]), 1)

        updated = await proxy_routes.update_proxy(
            1, proxy_routes.ProxyPayload(proxy="https://9.9.9.9:8443")
        )
        self.assertEqual(updated["proxies"][1]["url"], "https://9.9.9.9:8443")

        with self.assertRaises(HTTPException) as ctx:
            await proxy_routes.update_proxy(
                1, proxy_routes.ProxyPayload(proxy="http://1.2.3.4:8080")
            )
        self.assertEqual(ctx.exception.status_code, 409)

        deleted = await proxy_routes.delete_proxy(0)
        self.assertEqual(deleted["managed_count"], 1)
        self.assertEqual(deleted["proxies"][0]["url"], "https://9.9.9.9:8443")

        with self.assertRaises(HTTPException) as ctx:
            await proxy_routes.delete_proxy(4)
        self.assertEqual(ctx.exception.status_code, 404)

        listed = await proxy_routes.list_proxies()
        self.assertEqual(listed["managed_count"], 1)


if __name__ == "__main__":
    unittest.main()
