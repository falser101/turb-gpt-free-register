# -*- coding: utf-8 -*-
import io
import json
import unittest
import urllib.error
from unittest.mock import patch

import config.proxy as proxy_cfg
import core.chatgpt_plan as plan
import core.live_check_service as live_service
from config.env_loader import SECRET_ENV_KEYS
from webui import config_editor


class _DummyQueueSlot:
    def __init__(self):
        self.released = False

    def release(self):
        self.released = True


class ProxyApiParsingTests(unittest.TestCase):
    def test_parses_sample_sticky_response(self):
        payload = {
            "code": 200,
            "success": "success",
            "msg": "success",
            "error": "",
            "data": [{"ip": "165.154.163.104", "port": 12750}],
        }
        expected = "http://165.154.163.104:12750"
        self.assertEqual(proxy_cfg.parse_proxy_api_payload(payload), expected)
        self.assertEqual(proxy_cfg.parse_proxy_api_payload(json.dumps(payload)), expected)
        self.assertEqual(
            proxy_cfg.parse_proxy_api_payload(json.dumps(payload).encode("utf-8")),
            expected,
        )

    def test_parses_generic_shapes_and_normalizes_shorthand(self):
        cases = [
            ({"proxy": "1.2.3.4:8080"}, "http://1.2.3.4:8080"),
            ({"data": {"host": "proxy.example.test", "port": "3128"}}, "http://proxy.example.test:3128"),
            ({"data": "socks5://user:pass@proxy.example.test:1080"}, "socks5://user:pass@proxy.example.test:1080"),
            ("1.2.3.4:8080", "http://1.2.3.4:8080"),
            ([{"ip": "1.2.3.4", "port": 8080}], "http://1.2.3.4:8080"),
        ]
        for payload, expected in cases:
            with self.subTest(payload=payload):
                self.assertEqual(proxy_cfg.parse_proxy_api_payload(payload), expected)

    def test_rejects_error_payload(self):
        with self.assertRaisesRegex(proxy_cfg.ProxyProviderError, "code=401"):
            proxy_cfg.parse_proxy_api_payload({
                "code": 401, "success": "failed", "msg": "invalid key", "data": [],
            })
        with self.assertRaisesRegex(proxy_cfg.ProxyProviderError, "error="):
            proxy_cfg.parse_proxy_api_payload({"error": "quota exhausted", "data": []})

    def test_invalid_or_empty_entries_yield_empty_proxy(self):
        self.assertEqual(proxy_cfg.parse_proxy_api_payload({"code": 200, "data": []}), "")
        self.assertEqual(
            proxy_cfg.parse_proxy_api_payload({"code": 200, "data": [{"ip": "1.2.3.4", "port": 0}]}),
            "",
        )
        self.assertEqual(proxy_cfg.parse_proxy_api_payload("<html>error</html>"), "")


class ProxyApiFetchTests(unittest.TestCase):
    def test_fetch_retries_then_returns_proxy(self):
        with patch.object(proxy_cfg, "PROXY_API_URL", "http://api.example.test/gen?key=secret"), \
             patch.object(proxy_cfg, "PROXY_API_TIMEOUT", 5.0), \
             patch.object(proxy_cfg, "PROXY_API_RETRIES", 2), \
             patch.object(
                 proxy_cfg,
                 "_fetch_dynamic_proxy_once",
                 side_effect=[proxy_cfg.ProxyProviderError("temporary"), "http://1.2.3.4:8080"],
             ) as fetch:
            result = proxy_cfg.fetch_dynamic_proxy()
        self.assertEqual(result, "http://1.2.3.4:8080")
        self.assertEqual(fetch.call_count, 2)
        fetch.assert_called_with("http://api.example.test/gen?key=secret", 5.0)

    def test_fetch_raises_after_all_retries(self):
        with patch.object(proxy_cfg, "PROXY_API_URL", "http://api.example.test/gen"), \
             patch.object(proxy_cfg, "PROXY_API_RETRIES", 2), \
             patch.object(
                 proxy_cfg,
                 "_fetch_dynamic_proxy_once",
                 side_effect=proxy_cfg.ProxyProviderError("down"),
             ) as fetch:
            with self.assertRaisesRegex(proxy_cfg.ProxyProviderError, "连续 3 次失败"):
                proxy_cfg.fetch_dynamic_proxy()
        self.assertEqual(fetch.call_count, 3)

    def test_fetch_once_reads_json_response_with_direct_opener(self):
        class _Response:
            status = 200

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def read(self, _limit=-1):
                return json.dumps({
                    "code": 200, "success": "success", "error": "",
                    "data": [{"ip": "165.154.163.104", "port": 12750}],
                }).encode("utf-8")

        class _Opener:
            def __init__(self):
                self.request = None
                self.timeout = None

            def open(self, request, timeout=None):
                self.request = request
                self.timeout = timeout
                return _Response()

        opener = _Opener()
        with patch.object(proxy_cfg.urllib.request, "build_opener", return_value=opener) as build:
            result = proxy_cfg._fetch_dynamic_proxy_once("http://api.example.test/gen?key=secret", 7.5)
        self.assertEqual(result, "http://165.154.163.104:12750")
        self.assertEqual(opener.timeout, 7.5)
        self.assertEqual(opener.request.get_method(), "GET")
        self.assertEqual(opener.request.get_header("Accept"), "application/json")
        build.assert_called_once()
        self.assertIsInstance(build.call_args.args[0], proxy_cfg.urllib.request.ProxyHandler)

    def test_fetch_once_includes_api_error_body_on_http_error(self):
        body = json.dumps({
            "code": 400, "success": "", "msg": "IP Whitelist Check Failed",
            "error": "IP Whitelist Check Failed", "data": [],
        }).encode("utf-8")
        error = urllib.error.HTTPError(
            "http://api.example.test/gen", 400, "Bad Request", {}, io.BytesIO(body),
        )

        class _Opener:
            def open(self, request, timeout=None):
                raise error

        with patch.object(proxy_cfg.urllib.request, "build_opener", return_value=_Opener()):
            with self.assertRaisesRegex(proxy_cfg.ProxyProviderError, "IP Whitelist Check Failed"):
                proxy_cfg._fetch_dynamic_proxy_once("http://api.example.test/gen", 5.0)

    def test_pick_proxy_prefers_dynamic_api(self):
        with patch.object(proxy_cfg, "PROXY_API_URL", "http://api.example.test/gen"), \
             patch.object(proxy_cfg, "PROXY_POOL", ["http://static.example.test:8080"]), \
             patch.object(proxy_cfg, "fetch_dynamic_proxy", return_value="http://1.2.3.4:8080") as fetch:
            self.assertEqual(proxy_cfg.pick_proxy(), "http://1.2.3.4:8080")
        fetch.assert_called_once_with()

    def test_pick_proxy_falls_back_to_static_pool(self):
        with patch.object(proxy_cfg, "PROXY_API_URL", "http://api.example.test/gen"), \
             patch.object(proxy_cfg, "PROXY_POOL", ["http://static.example.test:8080"]), \
             patch.object(proxy_cfg, "PROXY_API_FALLBACK_TO_POOL", True), \
             patch.object(proxy_cfg, "PROXY_API_ALLOW_DIRECT", False), \
             patch.object(proxy_cfg, "fetch_dynamic_proxy", side_effect=proxy_cfg.ProxyProviderError("down")):
            self.assertEqual(proxy_cfg.pick_proxy(), "http://static.example.test:8080")

    def test_pick_proxy_never_silently_uses_direct_on_dynamic_failure(self):
        with patch.object(proxy_cfg, "PROXY_API_URL", "http://api.example.test/gen"), \
             patch.object(proxy_cfg, "PROXY_POOL", []), \
             patch.object(proxy_cfg, "PROXY_API_FALLBACK_TO_POOL", True), \
             patch.object(proxy_cfg, "PROXY_API_ALLOW_DIRECT", False), \
             patch.object(proxy_cfg, "fetch_dynamic_proxy", side_effect=proxy_cfg.ProxyProviderError("down")):
            with self.assertRaises(proxy_cfg.ProxyProviderError):
                proxy_cfg.pick_proxy()

    def test_pick_proxy_allows_direct_only_when_explicitly_enabled(self):
        with patch.object(proxy_cfg, "PROXY_API_URL", "http://api.example.test/gen"), \
             patch.object(proxy_cfg, "PROXY_POOL", []), \
             patch.object(proxy_cfg, "PROXY_API_FALLBACK_TO_POOL", False), \
             patch.object(proxy_cfg, "PROXY_API_ALLOW_DIRECT", True), \
             patch.object(proxy_cfg, "fetch_dynamic_proxy", side_effect=proxy_cfg.ProxyProviderError("down")):
            self.assertEqual(proxy_cfg.pick_proxy(), "")

    def test_pick_proxy_without_api_keeps_static_behavior(self):
        with patch.object(proxy_cfg, "PROXY_API_URL", ""), \
             patch.object(proxy_cfg, "PROXY_POOL", ["socks5://static.example.test:1080"]):
            self.assertEqual(proxy_cfg.pick_proxy(), "socks5://static.example.test:1080")
        with patch.object(proxy_cfg, "PROXY_API_URL", ""), \
             patch.object(proxy_cfg, "PROXY_POOL", []):
            self.assertEqual(proxy_cfg.pick_proxy(), "")


class ProxyApiConfigTests(unittest.TestCase):
    def test_webui_exposes_dynamic_proxy_fields(self):
        fields = {field["key"]: field for field in config_editor.EDITABLE_FIELDS}
        self.assertEqual(fields["PROXY_API_URL"]["type"], "str")
        self.assertTrue(fields["PROXY_API_URL"].get("secret"))
        self.assertEqual(fields["PROXY_API_URL"]["storage"], "env")
        self.assertEqual(fields["PROXY_API_TIMEOUT"]["type"], "float")
        self.assertEqual(fields["PROXY_API_RETRIES"]["type"], "int")
        self.assertEqual(fields["PROXY_API_FALLBACK_TO_POOL"]["type"], "bool")
        self.assertEqual(fields["PROXY_API_ALLOW_DIRECT"]["type"], "bool")
        for key in (
            "PROXY_API_URL", "PROXY_API_TIMEOUT", "PROXY_API_RETRIES",
            "PROXY_API_FALLBACK_TO_POOL", "PROXY_API_ALLOW_DIRECT",
        ):
            self.assertEqual(fields[key]["group"], "代理池")
        self.assertIn("PROXY_API_URL", SECRET_ENV_KEYS)

    def test_plan_check_route_uses_dynamic_proxy(self):
        with patch("config.proxy.PLAN_CHECK_PROXY", []), \
             patch("config.proxy.PLAN_CHECK_PROXY_MODE", "auto"), \
             patch("config.proxy.PROXY_API_URL", "http://api.example.test/gen"), \
             patch("config.proxy.PROXY_POOL", []), \
             patch("config.proxy.PLAN_CHECK_UPSTREAM_PROXY", ""), \
             patch.object(proxy_cfg, "pick_proxy", return_value="http://1.2.3.4:8080"):
            route = plan.resolve_plan_check_route(None)
        self.assertEqual(route["proxy"], "http://1.2.3.4:8080")
        self.assertEqual(route["network_route"], "proxy")

    def test_plan_check_route_auto_does_not_hide_dynamic_failure_as_direct(self):
        with patch("config.proxy.PLAN_CHECK_PROXY", []), \
             patch("config.proxy.PLAN_CHECK_PROXY_MODE", "auto"), \
             patch("config.proxy.PROXY_API_URL", "http://api.example.test/gen"), \
             patch("config.proxy.PROXY_POOL", []), \
             patch.object(proxy_cfg, "pick_proxy", side_effect=proxy_cfg.ProxyProviderError("down")):
            with self.assertRaises(proxy_cfg.ProxyProviderError):
                plan.resolve_plan_check_route(None)


class ProxyApiLiveCheckTests(unittest.TestCase):
    def test_live_check_rotates_to_fresh_dynamic_proxy_without_direct_fallback(self):
        slot = _DummyQueueSlot()
        failed = {"ok": False, "status": "failed", "error": "HTTP Error 403: blocked"}
        success = {"ok": True, "status": "live", "access_token": "new-token"}
        proxy_a = "http://proxy-a.example.test:1080"
        proxy_b = "http://proxy-b.example.test:1080"

        with patch.object(live_service, "_QUEUE_SLOTS", slot), \
             patch.object(live_service.db, "mark_account_live_check_running", return_value=True), \
             patch.object(live_service.db, "get_account", return_value={"email": "user@example.com"}), \
             patch.object(live_service.db, "update_account_liveness"), \
             patch.object(live_service, "_append_log"), \
             patch("config.proxy.PLAN_CHECK_PROXY", []), \
             patch("config.proxy.PROXY_POOL", ["http://static-pool.example.test:8080"]), \
             patch("config.proxy.PROXY_API_URL", "http://api.example.test/gen"), \
             patch("config.proxy.PROXY_API_FALLBACK_TO_POOL", True), \
             patch("config.proxy.PROXY_API_ALLOW_DIRECT", False), \
             patch("config.proxy.PLAN_CHECK_PROXY_MODE", "auto"), \
             patch("config.proxy.PLAN_CHECK_UPSTREAM_PROXY", ""), \
             patch("config.proxy.PLAN_CHECK_MAX_ATTEMPTS", 3), \
             patch.object(proxy_cfg, "pick_proxy", side_effect=[proxy_a, proxy_b]) as pick, \
             patch.object(live_service, "check_account_liveness", side_effect=[failed, success]) as check:
            result = live_service._run_live_check(
                account_id=1, email="user@example.com", proxy=None, trigger="manual",
            )

        self.assertTrue(result["ok"])
        self.assertEqual([c.kwargs["proxy"] for c in check.call_args_list], [proxy_a, proxy_b])
        self.assertEqual(pick.call_count, 2)
        self.assertTrue(slot.released)

    def test_live_check_stops_when_dynamic_refresh_fails_instead_of_direct(self):
        slot = _DummyQueueSlot()
        failed = {"ok": False, "status": "failed", "error": "HTTP Error 403: blocked"}
        proxy_a = "http://proxy-a.example.test:1080"

        def pick_side_effect():
            if pick_side_effect.calls == 0:
                pick_side_effect.calls += 1
                return proxy_a
            raise proxy_cfg.ProxyProviderError("refresh down")

        pick_side_effect.calls = 0

        with patch.object(live_service, "_QUEUE_SLOTS", slot), \
             patch.object(live_service.db, "mark_account_live_check_running", return_value=True), \
             patch.object(live_service.db, "get_account", return_value={"email": "user@example.com"}), \
             patch.object(live_service.db, "update_account_liveness"), \
             patch.object(live_service, "_append_log"), \
             patch("config.proxy.PLAN_CHECK_PROXY", []), \
             patch("config.proxy.PROXY_POOL", []), \
             patch("config.proxy.PROXY_API_URL", "http://api.example.test/gen"), \
             patch("config.proxy.PROXY_API_ALLOW_DIRECT", False), \
             patch("config.proxy.PLAN_CHECK_PROXY_MODE", "auto"), \
             patch("config.proxy.PLAN_CHECK_UPSTREAM_PROXY", ""), \
             patch("config.proxy.PLAN_CHECK_MAX_ATTEMPTS", 3), \
             patch.object(proxy_cfg, "pick_proxy", side_effect=pick_side_effect), \
             patch.object(live_service, "check_account_liveness", return_value=failed) as check:
            result = live_service._run_live_check(
                account_id=1, email="user@example.com", proxy=None, trigger="manual",
            )

        self.assertFalse(result["ok"])
        self.assertEqual(check.call_count, 1)
        self.assertEqual(check.call_args.kwargs["proxy"], proxy_a)
        self.assertTrue(slot.released)

    def test_live_check_fails_when_initial_dynamic_fetch_fails(self):
        slot = _DummyQueueSlot()
        with patch.object(live_service, "_QUEUE_SLOTS", slot), \
             patch.object(live_service.db, "mark_account_live_check_running", return_value=True), \
             patch.object(live_service.db, "get_account", return_value={"email": "user@example.com"}), \
             patch.object(live_service.db, "update_account_liveness") as update, \
             patch.object(live_service, "_append_log"), \
             patch("config.proxy.PLAN_CHECK_PROXY", []), \
             patch("config.proxy.PROXY_POOL", []), \
             patch("config.proxy.PROXY_API_URL", "http://api.example.test/gen"), \
             patch("config.proxy.PROXY_API_ALLOW_DIRECT", False), \
             patch("config.proxy.PLAN_CHECK_PROXY_MODE", "auto"), \
             patch.object(proxy_cfg, "pick_proxy", side_effect=proxy_cfg.ProxyProviderError("down")), \
             patch.object(live_service, "check_account_liveness") as check:
            result = live_service._run_live_check(
                account_id=1, email="user@example.com", proxy=None, trigger="manual",
            )

        self.assertFalse(result["ok"])
        self.assertIn("ProxyProviderError", result["error"])
        check.assert_not_called()
        update.assert_called_once()
        self.assertTrue(slot.released)


if __name__ == "__main__":
    unittest.main()
