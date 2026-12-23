import importlib.util
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from qudao.transport import post


class TransportTest(unittest.TestCase):
    def test_model_list_no_internal_egress(self):
        from qudao.transport import get
        with self.assertRaises(ValueError):
            get("https://127.0.0.1/v1/models", {})

    def test_no_internal_egress(self):
        for url in ("http://example.com", "https://127.0.0.1", "https://10.1.0.11",
                    "https://169.254.169.254", "https://example.com:1234"):
            with self.assertRaises(ValueError):
                post(url, {}, {})


@unittest.skipUnless(importlib.util.find_spec("flask"), "install requirements-portal.txt")
class PortalTest(unittest.TestCase):
    def setUp(self):
        from qudao.portal import create_app

        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.directory = directory.name
        self.app = create_app(directory.name)
        self.app.testing = True
        self.admin = self.app.test_client()
        password = Path(directory.name, "admin-password").read_text().strip()
        self.login(self.admin, "admin", password)
        self.customer = self.add_customer("供应商甲")

    def login(self, client, username, password):
        response = client.post("/api/login", json=dict(username=username, password=password))
        self.assertEqual(response.status_code, 200)

    def add_customer(self, username):
        password = "example-password"
        response = self.admin.post("/api/users", json=dict(username=username, password=password))
        self.assertEqual(response.status_code, 200)
        client = self.app.test_client()
        self.login(client, username, password)
        return client

    def test_permissions(self):
        self.assertEqual(self.app.test_client().get("/api/state").status_code, 401)
        for path in ("access", "policy", "review", "users"):
            self.assertEqual(self.customer.post("/api/" + path, json={}).status_code, 403)
        self.assertEqual(self.admin.post("/api/run", data="{}").status_code, 415)
        self.assertEqual(self.admin.post("/api/policy", json={"kind": "studio", "policy": {}}).status_code, 400)
        owner = self.admin.get("/api/state").json["users"][0]["id"]
        self.admin.post("/api/access", json=dict(id=owner, active=False))
        self.assertEqual(self.customer.get("/api/state").status_code, 401)

    def test_cache_policy_bounds(self):
        item = self.admin.get("/api/state").json["catalog"]["openai"]["policy"]
        for bad in (dict(item, cache_samples=1), dict(item, cache_samples=21),
                    dict(item, min_cache_hit=101)):
            self.assertEqual(self.admin.post("/api/policy", json=dict(kind="openai", policy=bad)).status_code, 400)
        good = dict(item, cache_samples=8, min_cache_hit=60)
        self.assertEqual(self.admin.post("/api/policy", json=dict(kind="openai", policy=good)).status_code, 200)
        policy = self.customer.get("/api/state").json["catalog"]["openai"]["policy"]
        self.assertEqual((policy["cache_samples"], policy["min_cache_hit"]), (8, 60))

    def test_password_change(self):
        response = self.customer.post("/api/password", json={
            "current": "example-password", "password": "another-password"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.customer.get("/api/state").status_code, 401)
        self.login(self.customer, "供应商甲", "another-password")

    def channel(self, name, models, mapping=None):
        data = dict(name=name, kind="gpt_sub", protocol="chat", url="https://example.org/v1",
                    key="temporary-key-" + name, models=models)
        if mapping is not None:
            data["mapping"] = mapping
        response = self.customer.post("/api/channel", json=data)
        self.assertEqual(response.status_code, 200, response.json)
        return dict(data, id=response.json["id"])

    def test_temporary_channels(self):
        entry = self.channel("alpha", ["gpt-4o"])
        target = dict(id=entry["id"])
        self.assertNotIn(entry["key"], self.customer.get("/api/state").text)
        second = self.app.test_client()
        self.login(second, "供应商甲", "example-password")
        self.assertEqual([item["id"] for item in second.get("/api/state").json["channels"]], [entry["id"]])
        self.assertEqual(self.admin.get("/api/state").json["channels"], [])
        self.assertEqual(self.admin.post("/api/run", json=target).status_code, 404)
        edit = dict(entry, name="beta", key="")
        self.assertEqual(self.customer.post("/api/channel", json=edit).status_code, 200)
        for changes in (dict(models=["gpt-4o"] * 2), dict(models=[]), dict(models=["not/a/model"])):
            self.assertEqual(self.customer.post("/api/channel", json=dict(edit, **changes)).status_code, 400)
        for changes in (dict(url="https://another.org/v1"), dict(protocol="responses")):
            response = self.customer.post("/api/channel", json=dict(edit, **changes))
            self.assertEqual(response.status_code, 200, response.json)
        saved = self.customer.get("/api/state").json["channels"][0]
        self.assertNotIn(entry["key"], json.dumps(saved))
        self.customer.post("/api/logout", json={})
        self.login(self.customer, "供应商甲", "example-password")
        self.assertEqual([item["id"] for item in self.customer.get("/api/state").json["channels"]], [entry["id"]])
        self.assertEqual(self.customer.post("/api/remove", json=dict(id=entry["id"])).status_code, 200)
        self.assertEqual(self.customer.get("/api/state").json["channels"], [])

    def test_channel_key_view_and_copy(self):
        entry = self.channel("alpha", ["gpt-4o"], {"gpt-4o": "gpt-4o-mini"})
        response = self.customer.post("/api/channel/key", json=dict(id=entry["id"]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json["key"], entry["key"])
        other = self.add_customer("乙方")
        self.assertEqual(other.post("/api/channel/key", json=dict(id=entry["id"])).status_code, 404)
        self.assertEqual(self.admin.post("/api/channel/key", json=dict(id=entry["id"])).status_code, 404)
        self.assertEqual(self.customer.post("/api/channel/key", json=dict(id="missing")).status_code, 404)
        copied = self.customer.post("/api/channel/copy", json=dict(id=entry["id"]))
        self.assertEqual(copied.status_code, 200, copied.json)
        self.assertNotEqual(copied.json["id"], entry["id"])
        self.assertEqual(copied.json["name"], "alpha 副本")
        channels = self.customer.get("/api/state").json["channels"]
        self.assertEqual(len(channels), 2)
        clone = next(item for item in channels if item["id"] == copied.json["id"])
        self.assertEqual(clone["name"], "alpha 副本")
        self.assertEqual(clone["models"], entry["models"])
        self.assertEqual(clone["mapping"], {"gpt-4o": "gpt-4o-mini"})
        self.assertEqual(clone["url"], entry["url"])
        self.assertEqual(clone["protocol"], entry["protocol"])
        self.assertEqual(clone["kind"], entry["kind"])
        self.assertNotIn(entry["key"], self.customer.get("/api/state").text)
        self.assertEqual(other.post("/api/channel/copy", json=dict(id=entry["id"])).status_code, 404)
        clone_key = self.customer.post("/api/channel/key", json=dict(id=clone["id"]))
        self.assertEqual(clone_key.json["key"], entry["key"])
        again = self.customer.post("/api/channel/copy", json=dict(id=entry["id"]))
        self.assertEqual(again.json["name"], "alpha 副本 2")
        self.assertEqual(self.customer.post("/api/channel/copy", json=dict(id="missing")).status_code, 404)

    def test_channel_copy_respects_limit(self):
        ids = []
        for index in range(12):
            ids.append(self.channel(f"c{index}", ["gpt-4o"])["id"])
        response = self.customer.post("/api/channel/copy", json=dict(id=ids[0]))
        self.assertEqual(response.status_code, 400)
        self.assertEqual(len(self.customer.get("/api/state").json["channels"]), 12)

    def test_channel_protocol_matrix(self):
        state = self.customer.get("/api/state").json
        self.assertEqual(len(state["protocols"]), 10)
        for kind, item in state["catalog"].items():
            self.assertEqual(item["protocols"], list(state["protocols"]))
            for protocol in state["protocols"]:
                data = dict(name="cross", kind=kind, protocol=protocol, gateway=True,
                            key="temporary-secret", url="https://example.org", models=["model-1"])
                with self.subTest(kind=kind, protocol=protocol):
                    response = self.customer.post("/api/channel", json=data)
                    self.assertEqual(response.status_code, 200, response.json)
                    self.customer.post("/api/remove", json=dict(id=response.json["id"]))
        data.update(kind="bedrock", protocol="anthropic", gateway=False, models=["claude-3"])
        self.assertEqual(self.customer.post("/api/channel", json=data).status_code, 200)
        entry = self.customer.get("/api/state").json["channels"][0]
        self.assertTrue(entry["gateway"])
        self.assertEqual(entry["protocol"], "anthropic")
        self.assertEqual(self.customer.post("/api/channel", json=dict(data, name="bad", protocol="unknown")).status_code, 400)
        for url in ("https://[::1]/v1", "http://example.org/v1", "https://127.0.0.1/v1"):
            self.assertEqual(self.customer.post("/api/channel", json=dict(data, name="bad", url=url)).status_code, 400)

    def test_model_discovery(self):
        data = dict(kind="gpt_sub", protocol="chat", url="https://example.org/prefix/v1/", key="temporary-secret")
        ids = ["gpt-4o", "gpt-4o", "claude-3", "<invalid>", data["key"], None]
        reply = json.dumps({"data": [{"id": model} for model in ids]}).encode()
        with patch("qudao.portal.get", return_value=(200, {}, reply)) as fetch:
            response = self.customer.post("/api/models", json=data)
            self.assertEqual(response.json, dict(models=["gpt-4o", "claude-3"], skipped=3))
            fetch.assert_called_once_with("https://example.org/prefix/v1/models",
                                          {"Authorization": "Bearer temporary-secret"})
            response = self.customer.post("/api/models", json=dict(data, url="https://example.org"))
            self.assertEqual(response.status_code, 200)
            self.assertEqual(fetch.call_args.args[0], "https://example.org/v1/models")
            self.assertEqual(self.customer.get("/api/state").json["runs"], [])
            self.assertEqual(self.customer.get("/api/state").json["channels"], [])
            fetch.return_value = (401, {}, b"temporary-secret")
            response = self.customer.post("/api/models", json=data)
            self.assertEqual(response.status_code, 502)
            self.assertNotIn(data["key"], response.text)
            fetch.return_value = (200, {}, b"not-json")
            self.assertEqual(self.customer.post("/api/models", json=data).status_code, 502)

    def test_connection_mode_follows_address(self):
        for name, kind, protocol, url, gateway in (
                ("relay-vertex", "vertex", "vertex", "https://relay.example.org", True),
                ("official-openai", "openai", "chat", "https://api.openai.com", False),
                ("relay-openai", "openai", "responses", "https://relay.example.org", True)):
            data = dict(name=name, kind=kind, protocol=protocol, url=url, key="temporary-secret",
                        models=["gemini-2.5-flash" if protocol == "vertex" else "gpt-4o"])
            response = self.customer.post("/api/channel", json=data)
            self.assertEqual(response.status_code, 200, response.json)
            entry = next(item for item in self.customer.get("/api/state").json["channels"]
                         if item["id"] == response.json["id"])
            self.assertEqual(entry["gateway"], gateway)
            self.customer.post("/api/remove", json=dict(id=entry["id"]))

    def test_model_discovery_by_protocol(self):
        data = dict(kind="gpt_sub", protocol="chat", url="https://gateway.example.org/v1/chat/completions",
                    key="temporary-secret")
        with patch("qudao.portal.get", return_value=(200, {}, b'{"models":[{"name":"models/gemini-2.5-flash"},'
                    b'{"name":"publishers/google/models/gemini-2.5-pro"}]}')) as fetch:
            response = self.customer.post("/api/models", json=data)
            self.assertEqual(response.json, dict(models=["gemini-2.5-flash", "gemini-2.5-pro"], skipped=0))
            fetch.assert_called_once_with("https://gateway.example.org/v1/models",
                                          {"Authorization": "Bearer temporary-secret"})
        cases = (
            ("anthropic", "https://gateway.example.org/v1/messages", "https://gateway.example.org/v1/models",
             {"x-api-key": "temporary-secret", "anthropic-version": "2023-06-01"}),
            ("gemini", "https://gateway.example.org/v1beta", "https://gateway.example.org/v1beta/models",
             {"Authorization": "Bearer temporary-secret"}),
            ("gemini", "https://generativelanguage.googleapis.com", "https://generativelanguage.googleapis.com/v1beta/models",
             {"x-goog-api-key": "temporary-secret"}),
            ("vertex", "https://gateway.example.org", "https://gateway.example.org/v1/models",
             {"Authorization": "Bearer temporary-secret"}),
            ("vertex", "https://us-central1-aiplatform.googleapis.com/v1/projects/p/locations/us-central1/publishers/google",
             "https://us-central1-aiplatform.googleapis.com/v1/projects/p/locations/us-central1/publishers/google/models",
             {"Authorization": "Bearer temporary-secret"}),
            ("azure", "https://resource.openai.azure.com/openai/v1/chat/completions",
             "https://resource.openai.azure.com/openai/v1/models", {"api-key": "temporary-secret"}),
            ("azure", "https://gateway.example.org/openai/v1/chat/completions",
             "https://gateway.example.org/openai/v1/models", {"Authorization": "Bearer temporary-secret"}),
        )
        for protocol, url, destination, headers in cases:
            with self.subTest(protocol=protocol, url=url), patch(
                    "qudao.portal.get", return_value=(200, {}, b'{"data":[]}')) as fetch:
                response = self.customer.post("/api/models", json=dict(data, protocol=protocol, url=url))
                self.assertEqual(response.status_code, 200, response.json)
                fetch.assert_called_once_with(destination, headers)

    def test_native_anthropic_gemini_newapi_model_discovery(self):
        data = dict(name="native-relay", kind="anthropic", protocol="anthropic",
                    url="https://gateway.example.org", key="temporary-secret", models=["claude-sonnet-5-5"])
        reply = b'{"data":[{"id":"claude-sonnet-5-5"},{"id":"claude-sonnet-5"}]}'
        with patch("qudao.portal.get", return_value=(200, {}, reply)) as fetch:
            response = self.customer.post("/api/models", json=data)
            self.assertEqual(response.status_code, 200, response.json)
            self.assertEqual(response.json["models"], ["claude-sonnet-5-5", "claude-sonnet-5"])
            fetch.assert_called_once_with("https://gateway.example.org/v1/models",
                                          {"x-api-key": "temporary-secret", "anthropic-version": "2023-06-01"})
        # Gemini native channel: /v1beta/models primary, /v1/models fallback for NewAPI relays
        gemini = dict(name="gemini-relay", kind="gemini", protocol="gemini",
                      url="https://gateway.example.org", key="temporary-secret", models=["gemini-2.5-flash"])
        calls = []

        def get(destination, headers):
            calls.append((destination, headers))
            if destination.endswith("/v1beta/models"):
                return 404, {}, b"missing"
            return 200, {}, b'{"data":[{"id":"gemini-2.5-flash"},{"id":"gemini-2.5-pro"}]}'

        with patch("qudao.portal.get", side_effect=get):
            response = self.customer.post("/api/models", json=gemini)
            self.assertEqual(response.status_code, 200, response.json)
            self.assertEqual(response.json["models"], ["gemini-2.5-flash", "gemini-2.5-pro"])
            self.assertEqual([item[0] for item in calls], [
                "https://gateway.example.org/v1beta/models", "https://gateway.example.org/v1/models"])
            self.assertEqual(calls[0][1], {"Authorization": "Bearer temporary-secret"})
            self.assertEqual(calls[1][1], {"Authorization": "Bearer temporary-secret"})
        state = self.customer.get("/api/state").json
        self.assertIn("anthropic", state["catalog"])
        self.assertIn("gemini", state["catalog"])
        self.assertEqual(state["catalog"]["anthropic"]["family"], "Claude")
        self.assertEqual(state["catalog"]["gemini"]["family"], "Gemini")

    def test_discovery_saved_key_scope(self):
        entry = self.channel("alpha", ["gpt-4o"])
        data = dict(entry, key="")
        with patch("qudao.portal.get", return_value=(200, {}, b'{"data":[]}')) as fetch:
            self.assertEqual(self.admin.post("/api/models", json=data).status_code, 404)
            fetch.assert_not_called()
            for changes, destination in (
                    (dict(url="https://another.org"), "https://another.org/v1/models"),
                    (dict(protocol="responses"), "https://example.org/v1/models"),
                    (dict(kind="ccmax"), "https://example.org/v1/models")):
                fetch.reset_mock()
                response = self.customer.post("/api/models", json=dict(data, **changes))
                self.assertEqual(response.status_code, 200, response.json)
                fetch.assert_called_once_with(destination, {"Authorization": "Bearer " + entry["key"]})
            fetch.reset_mock()
            self.assertEqual(self.customer.post("/api/models", json=data).status_code, 200)
            fetch.assert_called_once_with("https://example.org/v1/models",
                                          {"Authorization": "Bearer " + entry["key"]})

    def test_model_discovery_fallback_v1(self):
        cases = (
            ("bedrock", "https://gateway.example.org",
             ["https://gateway.example.org/models", "https://gateway.example.org/v1/models"]),
            ("rerank", "https://gateway.example.org", ["https://gateway.example.org/v1/models"]),
            ("gemini", "https://gateway.example.org",
             ["https://gateway.example.org/v1beta/models", "https://gateway.example.org/v1/models"]),
            ("azure", "https://gateway.example.org",
             ["https://gateway.example.org/openai/v1/models", "https://gateway.example.org/v1/models"]),
            ("bedrock", "https://gateway.example.org/v1", ["https://gateway.example.org/v1/models"]),
        )
        data = dict(kind="gpt_sub", protocol="chat", url="https://gateway.example.org",
                    key="temporary-secret")
        for protocol, url, destinations in cases:
            calls = []

            def get(destination, headers, destinations=destinations, calls=calls):
                calls.append(destination)
                if destination != destinations[-1] or len(destinations) > 1 and destination == destinations[0]:
                    return 200, {}, b"<html>not api</html>"
                return 200, {}, b'{"data":[{"id":"model-1"}]}'

            with self.subTest(protocol=protocol, url=url), patch("qudao.portal.get", side_effect=get):
                response = self.customer.post("/api/models", json=dict(data, protocol=protocol, url=url))
                self.assertEqual(response.status_code, 200, response.json)
                self.assertEqual(response.json["models"], ["model-1"])
                self.assertEqual(calls, destinations)

            def fail_all(destination, headers, calls=calls):
                calls.append(destination)
                return 404, {}, b"not found"

        with patch("qudao.portal.get", side_effect=fail_all):
            response = self.customer.post("/api/models", json=dict(data, protocol="bedrock"))
            self.assertEqual(response.status_code, 502)
            self.assertIn("不支持模型列表", response.json["error"])

    def test_workbench_persists_across_restart(self):
        from qudao.portal import create_app

        entry = self.channel("persist", ["gpt-4o", "alias-model"], {"alias-model": "gpt-4o"})
        cookie = self.customer.get_cookie("qd_session")
        self.assertIsNotNone(cookie)
        restarted = create_app(self.directory)
        client = restarted.test_client()
        client.set_cookie("qd_session", cookie.value, domain="localhost")
        state = client.get("/api/state")
        self.assertEqual(state.status_code, 200)
        self.assertEqual([item["id"] for item in state.json["channels"]], [entry["id"]])
        self.assertEqual(state.json["channels"][0]["mapping"], {"alias-model": "gpt-4o"})
        with patch("qudao.portal.inspect_resource", return_value=dict(
                passed=True, success=100, p95_ms=1, checks=[dict(name="x", ok=True, detail="ok")])):
            response = client.post("/api/run", json=dict(id=entry["id"]))
            self.assertEqual(response.status_code, 200, response.json)
            for _ in range(100):
                rows = client.get("/api/state").json
                if rows["runs"] and rows["runs"][0]["result"]:
                    break
                time.sleep(0.01)
            self.assertEqual([item["id"] for item in rows["channels"]], [entry["id"]])

    def test_detail_page_transcript_and_delete(self):
        other = self.add_customer("乙方")
        transcript = [dict(stage="基础请求 1/5", method="POST",
                           url="https://relay.example.org/v1/chat/completions",
                           request_headers={"Authorization": "[已隐藏]", "Content-Type": "application/json"},
                           request_body='{"model":"gpt-4o","messages":[{"role":"user","content":"hello"}]}',
                           status=200, response_headers={"content-type": "application/json"},
                           response_body='{"error":"invalid token detail","reply":"模型回复示例"}', duration_ms=120.0,
                           outcome="HTTP 401", reply="模型回复示例"),
                      dict(stage="工具参数校验", method="POST", url="https://relay.example.org/v1/chat/completions",
                           request_headers={"Authorization": "[已隐藏]"}, request_body='{"model":"gpt-4o"}',
                           error="TimeoutError: read timed out", duration_ms=60000.0)]

        def inspect_result(*args, **kwargs):
            return dict(passed=False, success=0, p95_ms=321,
                        checks=[dict(name="随机回显", ok=False, detail="HTTP 401")],
                        requests=json.loads(json.dumps(transcript)))

        data = dict(kind="gpt_sub", url="https://relay.example.org", model="gpt-4o",
                    key="secret-ephemeral", protocol="chat")
        with patch("qudao.portal.inspect_resource", side_effect=inspect_result):
            response = self.customer.post("/api/run", json=data)
            self.assertEqual(response.status_code, 200, response.json)
            run_id = response.json["id"]
            for _ in range(100):
                row = self.admin.get("/api/state").json["runs"][0]
                if row["result"]:
                    break
                time.sleep(0.01)
        self.assertEqual(row["status"], "failed")
        state_text = self.admin.get("/api/state").text
        self.assertNotIn("invalid token detail", state_text)
        api = self.customer.get(f"/api/run/{run_id}")
        self.assertEqual(api.status_code, 200)
        self.assertEqual(api.json["run"]["requests"][0]["requests"][0]["response_body"],
                         '{"error":"invalid token detail","reply":"模型回复示例"}')
        self.assertEqual(other.get(f"/api/run/{run_id}").status_code, 404)
        page = self.customer.get(f"/runs/{run_id}")
        self.assertEqual(page.status_code, 200)
        text = page.get_data(as_text=True)
        for expected in ("随机回显", "HTTP 401", "invalid token detail", "基础请求 1/5",
                         "原始请求", "响应内容", "Headers", "Body", "模型回复", "模型回复示例"):
            self.assertIn(expected, text)
        self.assertNotIn("secret-ephemeral", text)
        self.assertEqual(other.get(f"/runs/{run_id}").status_code, 404)
        self.assertEqual(self.app.test_client().get(f"/runs/{run_id}").status_code, 302)
        self.assertEqual(self.admin.get(f"/runs/{run_id}").status_code, 200)
        link = self.customer.post("/api/share", json=dict(id=run_id)).json["url"]
        public = self.app.test_client().get(link)
        self.assertEqual(public.status_code, 200)
        public_text = public.get_data(as_text=True)
        for expected in ("随机回显", "HTTP 401", "invalid token detail", "基础请求 1/5",
                         "原始请求与响应", "模型回复示例", 'data-public="1"'):
            self.assertIn(expected, public_text)
        for private in ("secret-ephemeral", "供应商甲", 'data-action="delete"', 'data-action="share"',
                        'id="review"', "返回渠道测试"):
            self.assertNotIn(private, public_text)
        self.assertEqual(other.post("/api/delete", json=dict(id=run_id)).status_code, 404)
        self.assertEqual(self.customer.post("/api/delete", json=dict(id=run_id)).status_code, 200)
        self.assertEqual(self.customer.get(f"/runs/{run_id}").status_code, 404)
        self.assertEqual(self.admin.get("/api/state").json["runs"], [])
        self.assertEqual(self.app.test_client().get(link).status_code, 404)

    def save_channel(self, data=None):
        payload = dict(kind="openai", url="https://api.openai.com/v1", model="gpt-4o",
                       key="secret-ephemeral", protocol="chat", name="渠道A")
        payload.update(data or {})
        response = self.customer.post("/api/channel", json=payload)
        self.assertEqual(response.status_code, 200, response.json)
        return response.json["id"]

    def wait_run(self, client=None, run_id=1):
        client = client or self.customer
        for _ in range(200):
            row = next(item for item in client.get("/api/state").json["runs"] if item["id"] == run_id)
            if row["status"] not in ("queued", "running"):
                return row
            time.sleep(0.01)
        self.fail("worker did not finish")

    def test_rerun_selected_groups_reuses_key_and_merges(self):
        channel_id = self.save_channel()
        old = dict(passed=True, success=100, p95_ms=300,
                   checks=[dict(name="随机回显", ok=True, detail="ok", group="basic"),
                           dict(name="提示缓存命中率", ok=True, detail="ok", group="cache")],
                   requests=[dict(stage="基础请求 1/5", method="POST", url="https://api.openai.com/v1",
                                  request_headers={}, request_body="{}", status=200,
                                  response_headers={}, response_body="{}", outcome="成功")])
        with patch("qudao.portal.inspect_resource", return_value=dict(old)):
            response = self.customer.post("/api/run", json=dict(id=channel_id))
            self.assertEqual(response.status_code, 200, response.json)
            run_id = response.json["id"]
            row = self.wait_run(run_id=run_id)
        self.assertEqual(row["status"], "pending")
        new = dict(passed=False, success=None, p95_ms=None,
                   checks=[dict(name="提示缓存命中率", ok=False, detail="命中 0%", group="cache")],
                   requests=[dict(stage="提示缓存命中校验", method="POST", url="https://api.openai.com/v1",
                                  request_headers={}, request_body="{}", status=200,
                                  response_headers={}, response_body="{}", outcome="成功")])
        with patch("qudao.portal.inspect_resource", return_value=new) as inspect:
            response = self.customer.post("/api/rerun", json=dict(id=run_id, groups=["cache"]))
            self.assertEqual(response.status_code, 200, response.json)
            row = self.wait_run(run_id=run_id)
            self.assertEqual(inspect.call_args.kwargs["probes"], ["cache"])
            self.assertEqual(inspect.call_args.args[4], "secret-ephemeral")
        self.assertEqual(row["status"], "failed")
        model = row["result"]["models"][0]
        self.assertEqual(model["success"], 100)
        self.assertEqual(model["p95_ms"], 300)
        checks = {check["name"]: check for check in model["checks"]}
        self.assertIn("随机回显", checks)
        self.assertTrue(checks["随机回显"]["ok"])
        self.assertFalse(checks["提示缓存命中率"]["ok"])
        self.assertEqual(checks["提示缓存命中率"]["detail"], "命中 0%")
        api = self.customer.get(f"/api/run/{run_id}").json["run"]
        stages = [req["stage"] for req in api["requests"][0]["requests"]]
        self.assertEqual(stages, ["提示缓存命中校验"])
        page = self.customer.get(f"/runs/{run_id}").get_data(as_text=True)
        self.assertIn('id="rerun"', page)
        self.assertIn('value="cache"', page)
        self.assertNotIn("secret-ephemeral", page)

    def test_rerun_validation(self):
        channel_id = self.save_channel()
        result = dict(passed=True, success=100, p95_ms=300,
                      checks=[dict(name="随机回显", ok=True, detail="ok", group="basic")])
        with patch("qudao.portal.inspect_resource", return_value=dict(result)):
            run_id = self.customer.post("/api/run", json=dict(id=channel_id)).json["id"]
            row = self.wait_run(run_id=run_id)
        self.assertEqual(row["status"], "pending")
        for groups in ([], ["unknown"], "basic", ["basic", "basic"]):
            response = self.customer.post("/api/rerun", json=dict(id=run_id, groups=groups))
            self.assertEqual(response.status_code, 400, groups)
        response = self.customer.post("/api/rerun", json=dict(id=run_id, groups=["signature"]))
        self.assertEqual(response.status_code, 400)
        other = self.add_customer("乙方")
        self.assertEqual(other.post("/api/rerun", json=dict(id=run_id, groups=["basic"])).status_code, 404)
        self.assertEqual(other.post("/api/rerun", json=dict(id=9999, groups=["basic"])).status_code, 404)

    def test_full_retest_replaces_result_and_uses_latest_policy(self):
        channel_id = self.save_channel()
        old = dict(passed=False, success=100, p95_ms=300,
                   checks=[dict(name="随机回显", ok=False, detail="旧结果", group="basic")])
        with patch("qudao.portal.inspect_resource", return_value=dict(old)):
            run_id = self.customer.post("/api/run", json=dict(id=channel_id)).json["id"]
            row = self.wait_run(run_id=run_id)
        self.assertEqual(row["status"], "failed")
        new = dict(passed=True, success=100, p95_ms=200,
                   checks=[dict(name="随机回显", ok=True, detail="新结果", group="basic"),
                           dict(name="提示缓存命中率", ok=True, detail="命中 95%", group="cache")],
                   cache={"hit_ratio": 95.0, "samples": [], "sample_count": 2})
        with patch("qudao.portal.inspect_resource", return_value=dict(new)) as inspect:
            response = self.customer.post("/api/retest", json=dict(id=run_id))
            self.assertEqual(response.status_code, 200, response.json)
            row = self.wait_run(run_id=run_id)
            self.assertEqual(inspect.call_args.kwargs, {"upstream": None})
        self.assertEqual(row["status"], "pending")
        model = row["result"]["models"][0]
        self.assertEqual(model["p95_ms"], 200)
        checks = {check["name"]: check for check in model["checks"]}
        self.assertEqual(set(checks), {"随机回显", "提示缓存命中率"})
        self.assertTrue(checks["随机回显"]["detail"] == "新结果")
        self.assertEqual(model["cache"]["hit_ratio"], 95.0)
        page = self.customer.get(f"/runs/{run_id}").get_data(as_text=True)
        self.assertIn('data-action="retest"', page)
        self.assertIn("完整重测", page)

    def test_full_retest_requires_key_when_channel_removed(self):
        channel_id = self.save_channel()
        result = dict(passed=True, success=100, p95_ms=300,
                      checks=[dict(name="随机回显", ok=True, detail="ok", group="basic")])
        with patch("qudao.portal.inspect_resource", return_value=dict(result)):
            run_id = self.customer.post("/api/run", json=dict(id=channel_id)).json["id"]
            row = self.wait_run(run_id=run_id)
        self.assertEqual(self.customer.post("/api/remove", json=dict(id=channel_id)).status_code, 200)
        response = self.customer.post("/api/retest", json=dict(id=run_id))
        self.assertEqual(response.status_code, 409)
        self.assertTrue(response.json["need_key"])
        with patch("qudao.portal.inspect_resource", return_value=dict(result)) as inspect:
            response = self.customer.post("/api/retest", json=dict(id=run_id, key="new-secret"))
            self.assertEqual(response.status_code, 200, response.json)
            row = self.wait_run(run_id=run_id)
            self.assertEqual(inspect.call_args.args[4], "new-secret")
        self.assertEqual(row["status"], "pending")

    def test_old_record_can_rerun_newly_added_cache_probe(self):
        channel_id = self.save_channel()
        legacy_policy = dict(samples=5, min_success=100, max_p95_ms=10000,
                             require_stream=False, require_tools=False, require_limit=False,
                             require_profile=False, require_multiturn=False, require_signature=False,
                             require_params=False, require_cutoff=False, require_identity=False)
        legacy = dict(passed=True, success=100, p95_ms=300,
                      checks=[dict(name="随机回显", ok=True, detail="ok")])
        with patch("qudao.portal.inspect_resource", return_value=dict(legacy)):
            run_id = self.customer.post("/api/run", json=dict(id=channel_id)).json["id"]
            row = self.wait_run(run_id=run_id)
        self.assertEqual(row["status"], "pending")
        page = self.customer.get(f"/runs/{run_id}").get_data(as_text=True)
        self.assertIn('value="cache"', page)
        self.assertIn("提示缓存命中率", page)
        new = dict(passed=True, success=None, p95_ms=None,
                   cache={"hit_ratio": 91.0, "samples": [], "sample_count": 2},
                   checks=[dict(name="提示缓存命中率", ok=True, detail="命中 91%", group="cache")])
        with patch("qudao.portal.inspect_resource", return_value=new) as inspect:
            response = self.customer.post("/api/rerun", json=dict(id=run_id, groups=["cache"]))
            self.assertEqual(response.status_code, 200, response.json)
            row = self.wait_run(run_id=run_id)
            self.assertEqual(inspect.call_args.kwargs["probes"], ["cache"])
        self.assertEqual(row["status"], "pending")
        model = row["result"]["models"][0]
        checks = {check["name"]: check for check in model["checks"]}
        self.assertIn("随机回显", checks)
        self.assertTrue(checks["提示缓存命中率"]["ok"])
        self.assertEqual(model["cache"]["hit_ratio"], 91.0)
        self.assertEqual(model["success"], 100)

    def test_unlimited_models_and_mapping(self):
        models = [f"model-{index}" for index in range(1, 32)] + ["alias-model"]
        data = dict(name="many", kind="gpt_sub", protocol="chat", url="https://example.org/v1",
                    key="temporary-secret", models=models, mapping={"alias-model": "gpt-4o"})
        response = self.customer.post("/api/channel", json=data)
        self.assertEqual(response.status_code, 200, response.json)
        entry = self.customer.get("/api/state").json["channels"][0]
        self.assertEqual(len(entry["models"]), 32)
        self.assertEqual(entry["mapping"], {"alias-model": "gpt-4o"})
        for bad in ({"other": "gpt-4o"}, {"alias-model": "bad/model"}, {"alias-model": "temporary-secret"}):
            with self.subTest(mapping=bad):
                invalid = dict(data, name="bad-map", mapping=bad)
                self.assertEqual(self.customer.post("/api/channel", json=invalid).status_code, 400)
        calls = []

        def inspect(kind, protocol, url, model, key, policy, post, progress=None, upstream=None):
            calls.append((model, upstream))
            return dict(passed=True, success=100, p95_ms=1, checks=[dict(name="x", ok=True, detail="ok")])

        with patch("qudao.portal.inspect_resource", side_effect=inspect):
            response = self.customer.post("/api/run", json=dict(id=entry["id"]))
            self.assertEqual(response.status_code, 200, response.json)
            run_id = response.json["id"]
            for _ in range(300):
                row = self.customer.get("/api/state").json["runs"][0]
                if row["result"] and len(row["result"]["models"]) == 32:
                    break
                time.sleep(0.01)
            else:
                self.fail("run did not finish")
        self.assertEqual(row["mappings"], {"alias-model": "gpt-4o"})
        self.assertEqual(row["url"], "https://example.org/v1")
        self.assertCountEqual(calls, [(model, "gpt-4o" if model == "alias-model" else None)
                                      for model in models])
        self.assertIn("→ 上游模型 gpt-4o", self.customer.get(f"/runs/{run_id}").get_data(as_text=True))
        self.assertEqual(row["status"], "pending")

    def test_models_within_channel_run_concurrently(self):
        models = ["gpt-4o", "gpt-4.1"]
        channel_id = self.save_channel(dict(models=models))
        barrier = threading.Barrier(2, timeout=3)

        def inspect(kind, protocol, url, model, key, policy, post, progress=None, upstream=None):
            if progress:
                progress("基础请求 1/5")
            barrier.wait()
            return dict(passed=model == "gpt-4o", success=100, p95_ms=100,
                        checks=[dict(name="基础", ok=model == "gpt-4o", detail=model)])

        with patch("qudao.portal.inspect_resource", side_effect=inspect):
            response = self.customer.post("/api/run", json=dict(id=channel_id))
            self.assertEqual(response.status_code, 200, response.json)
            row = self.wait_run(run_id=response.json["id"])
        self.assertEqual(row["status"], "failed")
        self.assertEqual([item["model"] for item in row["result"]["models"]], models)
        self.assertEqual(row["result"]["models"][0]["checks"][0]["ok"], True)
        self.assertEqual(row["result"]["models"][1]["checks"][0]["ok"], False)

    def test_parallel_batches(self):
        first = self.channel("alpha", ["gpt-4o", "gpt-4.1"])
        second = self.channel("beta", ["gpt-4o"])
        release = threading.Event()
        parallel = threading.Event()
        calls = []

        def inspect(kind, protocol, url, model, key, policy, post, progress=None, upstream=None):
            if progress:
                progress("基础请求 1/5")
            calls.append((key, model, upstream))
            if key == first["key"]:
                release.wait(4)
            else:
                parallel.set()
            return dict(passed=model != "gpt-4.1", success=100, p95_ms=123, checks=[])

        with patch("qudao.portal.inspect_resource", side_effect=inspect):
            try:
                for entry in (first, second):
                    response = self.customer.post("/api/run", json=dict(id=entry["id"]))
                    self.assertEqual(response.status_code, 200)
                self.assertTrue(parallel.wait(2))
                running = None
                for _ in range(200):
                    partial = self.admin.get("/api/state").json["runs"]
                    running = next((row for row in partial if row["status"] == "running"), None)
                    if running:
                        break
                    time.sleep(0.01)
                self.assertIsNotNone(running)
                self.assertIn("基础请求 1/5", running["progress"])
                for path in ("run", "remove", "channel"):
                    response = self.customer.post("/api/" + path, json=dict(id=first["id"]))
                    self.assertEqual(response.status_code, 409)
            finally:
                release.set()
            for attempt in range(200):
                rows = self.admin.get("/api/state").json["runs"]
                if all(row["status"] in ("failed", "pending") for row in rows):
                    break
                time.sleep(.01)
        self.assertCountEqual(calls, [(entry["key"], model, None) for entry in (first, second)
                                      for model in entry["models"]])
        self.assertEqual([row["status"] for row in rows], ["pending", "failed"])
        report = self.customer.get(f"/api/export/{rows[1]['id']}").text
        for model in first["models"]:
            self.assertIn(model, report)
        self.assertNotIn(first["name"], report)
        self.assertNotIn(first["key"], report)

    def submit(self, passed):
        data = dict(kind="openai", url="https://api.openai.com/v1", model="gpt-4o",
                    key="secret-ephemeral", protocol="chat")
        result = dict(passed=passed, success=100, p95_ms=300,
                      checks=[dict(name="基础", ok=passed, detail="示例")])
        with patch("qudao.portal.inspect_resource", return_value=result):
            response = self.customer.post("/api/run", json=data)
            self.assertEqual(response.status_code, 200, response.json)
            for attempt in range(100):
                state = self.admin.get("/api/state")
                self.assertNotIn(data["key"], state.text)
                row = state.json["runs"][0]
                if row["result"]:
                    return row
                time.sleep(0.01)
        self.fail("worker did not finish")

    def test_lifecycle(self):
        other = self.add_customer("乙方")
        failed = self.submit(False)
        self.assertEqual(failed["status"], "failed")
        review = dict(id=failed["id"], status="approved")
        self.assertEqual(self.admin.post("/api/review", json=review).status_code, 409)
        row = self.submit(True)
        self.assertEqual(row["status"], "pending")
        policy = dict(row["policy"], samples=4 if row["policy"]["samples"] != 4 else 5)
        self.assertEqual(self.admin.post("/api/policy", json=dict(kind="openai", policy=policy)).status_code, 200)
        self.assertEqual(self.customer.get("/api/state").json["runs"][0]["policy"], row["policy"])
        self.assertEqual(other.get("/api/state").json["runs"], [])
        export = f"/api/export/{row['id']}"
        self.assertEqual(other.get(export).status_code, 404)
        self.assertIn("attachment", self.customer.get(export).headers["Content-Disposition"])
        target = dict(id=row["id"])
        self.assertEqual(other.post("/api/share", json=target).status_code, 404)
        link = self.customer.post("/api/share", json=target).json["url"]
        public = self.app.test_client()
        self.assertIn("待审核", public.get(link).text)
        self.admin.post("/api/review", json=dict(target, status="approved", note="内部备注"))
        report = public.get(link).text
        self.assertIn("已通过", report)
        self.assertIn("原始请求与响应", report)
        self.assertIn('data-public="1"', report)
        for private in ("供应商甲", "secret-ephemeral", "内部备注", 'data-action="delete"', 'id="review"'):
            self.assertNotIn(private, report)
        self.customer.post("/api/revoke", json=target)
        self.assertEqual(public.get(link).status_code, 404)
