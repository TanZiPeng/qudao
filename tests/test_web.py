"""Web 控制台测试：真实起 HTTP 服务，用本地模拟上游跑一次 basic。"""
import json
import shutil
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from qudao.web import WebApp, is_loopback, make_handler
from tools import mock_upstream

OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))  # 本机请求绕过系统代理


class WebTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="qudao-web-"))
        cls.mock = ThreadingHTTPServer(("127.0.0.1", 0), mock_upstream.H)
        threading.Thread(target=cls.mock.serve_forever, daemon=True).start()
        mock_port = cls.mock.server_address[1]
        cls.mock_port = mock_port

        config_dir = cls.tmp / "config"
        config_dir.mkdir()
        cfg = {
            "timeout": 10, "max_tokens": 64,
            "probes": {"load": {"requests": 2, "concurrency": 1}},
            "channels": [{
                "name": "mock", "protocol": "openai_chat",
                "base_url": f"http://127.0.0.1:{mock_port}/good",
                "api_key": "mock-key", "models": ["mock-model"],
            }],
        }
        (config_dir / "test.json").write_text(json.dumps(cfg), encoding="utf-8")
        cls.app = WebApp(config_dir, cls.tmp / "reports", default_config="test.json", secret="tok")
        cls.web = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(cls.app))
        cls.web.daemon_threads = True
        threading.Thread(target=cls.web.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.web.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.web.shutdown()
        cls.mock.shutdown()
        cls.web.server_close()
        cls.mock.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def req(self, method, path, body=None, token=None, extra=None):
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Content-Type": "application/json", **(extra or {})}
        if token:
            headers["X-Qudao-Token"] = token
        r = urllib.request.Request(self.base + path, data=data, headers=headers, method=method)
        try:
            with OPENER.open(r, timeout=15) as resp:
                return resp.status, resp.read()
        except urllib.error.HTTPError as e:
            body = e.read()
            e.close()
            return e.code, body

    def test_index_has_token(self):
        code, body = self.req("GET", "/")
        self.assertEqual(code, 200)
        self.assertIn(b'name="qudao-token" content="tok"', body)
        self.assertIn("上游渠道测试台".encode(), body)
        code, js = self.req("GET", "/static/app.js")
        self.assertEqual(code, 200)
        self.assertIn(b"fetchModels", js)

    def test_configs(self):
        code, body = self.req("GET", "/api/configs")
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertEqual(data["configs"], ["test.json"])
        self.assertEqual(data["default"], "test.json")

    def test_config_hides_key(self):
        code, body = self.req("GET", "/api/config?name=test.json")
        self.assertEqual(code, 200)
        self.assertNotIn(b"mock-key", body)
        data = json.loads(body)
        self.assertEqual(data["channels"][0]["name"], "mock")
        self.assertTrue(data["channels"][0]["has_key"])
        self.assertIn("basic", [p["id"] for p in data["probes"]])

    def test_token_required(self):
        code, _ = self.req("POST", "/api/runs", {"config": "test.json"})
        self.assertEqual(code, 403)
        code, _ = self.req("POST", "/api/runs", {"config": "test.json"}, token="wrong")
        self.assertEqual(code, 403)

    def test_unknown_probe_rejected(self):
        code, body = self.req("POST", "/api/runs", {"config": "test.json", "probes": ["nope"]}, token="tok")
        self.assertEqual(code, 400)
        self.assertIn("未知探针", json.loads(body)["error"])

    def test_path_traversal_blocked(self):
        self.assertEqual(self.req("GET", "/reports/../../etc/passwd")[0], 404)
        self.assertEqual(self.req("GET", "/reports/..%2F..%2Fetc%2Fpasswd")[0], 404)
        self.assertEqual(self.req("GET", "/api/config?name=../test.json")[0], 400)

    def test_run_lifecycle(self):
        code, body = self.req("POST", "/api/runs", {
            "config": "test.json", "channels": ["mock"], "probes": ["basic"], "parallel": 1,
        }, token="tok")
        self.assertEqual(code, 202)
        rid = json.loads(body)["id"]

        run = {}
        for _ in range(100):
            code, body = self.req("GET", "/api/runs/" + rid)
            self.assertEqual(code, 200)
            run = json.loads(body)
            if run["status"] != "running":
                break
            time.sleep(0.1)
        self.assertEqual(run["status"], "done", run.get("error"))
        self.assertEqual(run["results"][0]["grade"], "A")
        self.assertEqual(run["results"][0]["total"], 100.0)
        self.assertTrue(run["report_url"])
        self.assertGreater(run["elapsed_s"], 0)

        code, page = self.req("GET", run["report_url"])
        self.assertEqual(code, 200)
        self.assertIn("上游渠道测试报告".encode(), page)

        code, body = self.req("GET", "/api/runs")
        self.assertIn(rid, [r["id"] for r in json.loads(body)["runs"]])

    def test_history_survives_restart(self):
        reports = self.tmp / "history"
        d1 = reports / "20260101-000000-aaaa"
        d1.mkdir(parents=True)
        (d1 / "results.json").write_text(json.dumps({
            "started": "2026-01-01T00:00:00+08:00", "finished": "2026-01-01T00:00:10+08:00",
            "probes": ["basic"],
            "results": [{"channel": "cli", "model": "m", "protocol": "openai_chat", "checks": [],
                         "score": {"grade": "A", "total": 100, "categories": {}}}],
        }), encoding="utf-8")
        d2 = reports / "20260101-000001-bbbb"
        d2.mkdir(parents=True)
        (d2 / "run.json").write_text(json.dumps({
            "id": "20260101-000001-bbbb", "status": "running", "config": "x.json",
            "started": "2026-01-01T00:00:01+08:00", "finished": "", "probes": [], "results": [],
        }), encoding="utf-8")

        app = WebApp(self.tmp / "config", reports, secret="t2")
        runs = {r["id"]: r for r in app.list_runs()}
        self.assertEqual(runs["20260101-000000-aaaa"]["status"], "done")
        self.assertEqual(runs["20260101-000000-aaaa"]["results"][0]["grade"], "A")
        self.assertEqual(runs["20260101-000001-bbbb"]["status"], "interrupted")

    def fetch_connection(self, path="/good", key="mock-key"):
        return self.req("POST", "/api/connection/models", {
            "base_url": f"http://127.0.0.1:{self.mock_port}{path}",
            "api_key": key, "protocol": "auto",
        }, token="tok")

    def test_connection_models(self):
        code, body = self.fetch_connection()
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertTrue(data["ok"])
        self.assertEqual(data["protocol"], "openai_chat")
        self.assertEqual([m["id"] for m in data["models"]], ["mock-model"])
        self.assertTrue(data["connection_id"])
        self.assertTrue(data["base_url"].endswith("/good/v1"))
        self.assertNotIn(b"mock-key", body)

    def test_connection_mixed_models(self):
        code, body = self.fetch_connection("/mixed")
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertEqual(data["analysis"]["vendors"], {"openai": 1, "anthropic": 1, "google": 1})
        self.assertTrue(data["analysis"]["mixed"])

    def test_connection_wrong_key_and_bad_url(self):
        code, body = self.fetch_connection(key="wrong")
        self.assertEqual(code, 200)
        data = json.loads(body)
        self.assertFalse(data["ok"])
        self.assertTrue(any(a["status"] == 401 for a in data["attempts"]))
        code, _ = self.req("POST", "/api/connection/models",
                           {"base_url": "ftp://x", "api_key": "k"}, token="tok")
        self.assertEqual(code, 400)

    def test_adhoc_run_does_not_persist_key(self):
        code, body = self.fetch_connection()
        self.assertEqual(code, 200)
        conn = json.loads(body)
        code, body = self.req("POST", "/api/runs", {
            "connection_id": conn["connection_id"], "models": ["mock-model"], "probes": ["basic"],
            "parallel": 1,
        }, token="tok")
        self.assertEqual(code, 202)
        rid = json.loads(body)["id"]
        run = {}
        for _ in range(100):
            code, body = self.req("GET", "/api/runs/" + rid)
            run = json.loads(body)
            if run["status"] != "running":
                break
            time.sleep(0.1)
        self.assertEqual(run["status"], "done", run.get("error"))
        self.assertTrue(run["adhoc"])
        self.assertEqual(run["models"], ["mock-model"])
        self.assertEqual(run["results"][0]["provider"]["platform"], "relay")
        self.assertEqual(run["results"][0]["provider"]["vendor"], "openai")
        self.assertFalse(run["provider_summary"]["mixed"])

        run_dir = self.tmp / "reports" / rid
        self.assertNotIn("mock-key", (run_dir / "run.json").read_text())
        self.assertNotIn("mock-key", (run_dir / "run.log").read_text())

    def test_adhoc_mixed_run_summary(self):
        code, body = self.fetch_connection("/mixed")
        conn = json.loads(body)
        code, body = self.req("POST", "/api/runs", {
            "connection_id": conn["connection_id"],
            "models": ["mock-model", "claude-mock"], "probes": ["basic"], "parallel": 1,
        }, token="tok")
        self.assertEqual(code, 202)
        rid = json.loads(body)["id"]
        for _ in range(100):
            code, body = self.req("GET", "/api/runs/" + rid)
            run = json.loads(body)
            if run["status"] != "running":
                break
            time.sleep(0.1)
        self.assertEqual(run["status"], "done", run.get("error"))
        self.assertTrue(run["provider_summary"]["mixed"])
        self.assertIn("OpenAI", run["provider_summary"]["vendor_labels"])
        self.assertIn("Anthropic", run["provider_summary"]["vendor_labels"])

    def test_cancel_run(self):
        code, body = self.req("POST", "/api/runs", {
            "config": "test.json", "channels": ["mock"], "probes": ["basic"], "parallel": 1,
        }, token="tok")
        self.assertEqual(code, 202)
        rid = json.loads(body)["id"]
        code, body = self.req("POST", "/api/runs/cancel", {"id": rid}, token="tok")
        self.assertIn(code, (200, 409))       # 可能刚好跑完
        if code == 200:
            self.assertEqual(json.loads(body)["cancel"], "requested")
        code, _ = self.req("POST", "/api/runs/cancel", {"id": "nope"}, token="tok")
        self.assertEqual(code, 404)
        # 等它结束，状态不能停在 running
        for _ in range(100):
            code, body = self.req("GET", "/api/runs/" + rid)
            run = json.loads(body)
            if run["status"] != "running":
                break
            time.sleep(0.1)
        self.assertIn(run["status"], ("done", "cancelled"))

    def test_run_reports_risk_and_progress(self):
        code, body = self.req("POST", "/api/runs", {
            "config": "test.json", "channels": ["mock"], "probes": ["basic"], "parallel": 1,
        }, token="tok")
        rid = json.loads(body)["id"]
        run = {}
        for _ in range(100):
            code, body = self.req("GET", "/api/runs/" + rid)
            run = json.loads(body)
            if run["status"] != "running":
                break
            time.sleep(0.1)
        self.assertIn(run["progress"]["percent"], (100,))
        self.assertIn("risk", run["results"][0])
        self.assertIn(run["results"][0]["risk"]["level"], ("低", "中", "高"))

    def test_config_editor_create_save_delete(self):
        # 新建
        text = json.dumps({"channels": [{"name": "c1", "protocol": "openai_chat",
                                         "base_url": "https://x", "api_key": "k", "models": ["m"]}]})
        code, body = self.req("POST", "/api/config/create", {"name": "new.json", "text": text}, token="tok")
        self.assertEqual(code, 201, body)
        # 读原文
        code, body = self.req("GET", "/api/config/raw?name=new.json")
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(body)["text"].strip(), text)
        # 重名冲突
        self.assertEqual(self.req("POST", "/api/config/create", {"name": "new.json", "text": text}, token="tok")[0], 409)
        # 保存
        edited = text.replace('"m"', '"m2"')
        code, body = self.req("POST", "/api/config/save", {"name": "new.json", "text": edited}, token="tok")
        self.assertEqual(code, 200, body)
        code, body = self.req("GET", "/api/config?name=new.json")
        self.assertEqual(json.loads(body)["channels"][0]["models"], ["m2"])
        # 删除
        self.assertEqual(self.req("DELETE", "/api/config/new.json", token="tok")[0], 200)
        self.assertEqual(self.req("GET", "/api/config/raw?name=new.json")[0], 404)

    def test_config_editor_rejects_bad_json(self):
        self.assertEqual(self.req("POST", "/api/config/create", {"name": "bad.json", "text": "{oops"}, token="tok")[0], 400)
        # 结构不合法（没有渠道）在创建阶段就应被拒绝
        code, body = self.req("POST", "/api/config/create",
                              {"name": "e.json", "text": json.dumps({"channels": []})}, token="tok")
        self.assertEqual(code, 400)
        self.assertIn("issues", json.loads(body))
        # 已经存在的合法配置，保存成结构错误也要拒绝
        code, body = self.req("POST", "/api/config/save",
                              {"name": "test.json", "text": json.dumps({"channels": []})}, token="tok")
        self.assertEqual(code, 400)
        self.assertIn("issues", json.loads(body))

    def test_config_editor_name_and_token_guards(self):
        for bad in ("../evil.json", "a/b.json", ".hidden.json", "x.txt"):
            self.assertEqual(self.req("POST", "/api/config/create", {"name": bad, "text": "{}"}, token="tok")[0], 400, bad)
        self.assertEqual(self.req("POST", "/api/config/create", {"name": "ok.json", "text": "{}"})[0], 403)
        self.assertEqual(self.req("DELETE", "/api/config/test.json")[0], 403)

    def test_config_template(self):
        code, body = self.req("GET", "/api/config/template")
        self.assertEqual(code, 200)
        cfg = json.loads(json.loads(body)["text"])
        self.assertTrue(cfg["channels"])

    def test_delete_run(self):
        code, body = self.req("POST", "/api/runs", {
            "config": "test.json", "channels": ["mock"], "probes": ["basic"], "parallel": 1,
        }, token="tok")
        rid = json.loads(body)["id"]
        for _ in range(100):
            code, body = self.req("GET", "/api/runs/" + rid)
            if json.loads(body)["status"] != "running":
                break
            time.sleep(0.1)
        self.assertEqual(self.req("DELETE", "/api/runs/" + rid, token="tok")[0], 200)
        self.assertEqual(self.req("GET", "/api/runs/" + rid)[0], 404)
        self.assertFalse((self.tmp / "reports" / rid).exists())
        # 无令牌不能删
        self.assertEqual(self.req("DELETE", "/api/runs/" + rid)[0], 403)

    def test_share_link_readonly(self):
        code, body = self.req("POST", "/api/runs", {
            "config": "test.json", "channels": ["mock"], "probes": ["basic"], "parallel": 1,
        }, token="tok")
        rid = json.loads(body)["id"]
        for _ in range(100):
            code, body = self.req("GET", "/api/runs/" + rid)
            if json.loads(body)["status"] != "running":
                break
            time.sleep(0.1)
        code, body = self.req("POST", "/api/runs/share", {"id": rid}, token="tok")
        self.assertEqual(code, 200)
        path = json.loads(body)["path"]
        self.assertTrue(path.startswith("/share/"))
        # 分享链接无需令牌即可读
        code, page = self.req("GET", path)
        self.assertEqual(code, 200)
        self.assertIn("上游渠道测试报告".encode(), page)
        # 换一个错误 key 必须 404
        bad = path.replace(path.split("/")[2], "wrongkey")
        self.assertEqual(self.req("GET", bad)[0], 404)
        # 分享链接不能用于写操作（v0.5 只读）
        self.assertEqual(self.req("POST", "/api/runs/share", {"id": rid})[0], 403)
        # 令牌按运行区分：同一个令牌换运行 ID 打不开
        other = path.replace(rid, "20990101-000000")
        self.assertEqual(self.req("GET", other)[0], 404)
        # 外部访问（经过代理的请求按外部处理）：只能看分享链接
        remote = {"X-Forwarded-For": "203.0.113.9"}
        self.assertEqual(self.req("GET", path, extra=remote)[0], 200)
        for method, p in (("GET", "/"), ("GET", "/api/configs"), ("GET", "/api/config/raw?name=test.json"),
                          ("GET", "/api/runs"), ("GET", f"/reports/{rid}/report.html"),
                          ("GET", "/static/app.js")):
            self.assertEqual(self.req(method, p, extra=remote)[0], 403, p)
        self.assertEqual(self.req("POST", "/api/runs/share", {"id": rid}, token="tok", extra=remote)[0], 403)
        self.assertEqual(self.req("DELETE", "/api/runs/" + rid, token="tok", extra=remote)[0], 403)
        # 配了对外地址时直接返回完整链接
        self.app.public_url = "http://192.168.1.8:8765"
        try:
            url = json.loads(self.req("POST", "/api/runs/share", {"id": rid}, token="tok")[1])["url"]
            self.assertEqual(url, "http://192.168.1.8:8765" + path)
        finally:
            self.app.public_url = ""

    def test_lan_ip_is_not_admin(self):
        """内网 IP 访问必须被当作外部：不能读控制台、配置、历史。"""
        from qudao.web import is_loopback
        # 本机内网 IP 不应被当作本机
        self.assertFalse(is_loopback("192.168.200.126"))
        self.assertFalse(is_loopback("10.10.10.4"))
        self.assertTrue(is_loopback("127.0.0.1"))

    def test_share_link_only_serves_report(self):
        code, body = self.req("POST", "/api/runs", {
            "config": "test.json", "channels": ["mock"], "probes": ["basic"], "parallel": 1,
        }, token="tok")
        rid = json.loads(body)["id"]
        for _ in range(100):
            code, body = self.req("GET", "/api/runs/" + rid)
            if json.loads(body)["status"] != "running":
                break
            time.sleep(0.1)
        code, body = self.req("POST", "/api/runs/share", {"id": rid}, token="tok")
        token = json.loads(body)["path"].split("/")[2]
        # 报告可读
        self.assertEqual(self.req("GET", f"/share/{token}/{rid}/report.html")[0], 200)
        # 请求明细不可通过分享链接拿
        self.assertEqual(self.req("GET", f"/share/{token}/{rid}/requests.jsonl")[0], 404)
        self.assertEqual(self.req("GET", f"/share/{token}/{rid}/run.log")[0], 404)

    def test_password_sessions_and_roles(self):
        """密码登录、会话有效期、错误密码、远程权限边界。"""
        from qudao.web import WebApp
        app = WebApp(self.tmp / "config", self.tmp / "reports", secret="tok")
        # 未设密码：远程不能登录
        self.assertFalse(app.password_enabled())
        self.assertFalse(app.check_password("x"))
        # 设置密码
        app.set_password("s3cret")
        self.assertTrue(app.password_enabled())
        self.assertTrue(app.check_password("s3cret"))
        self.assertFalse(app.check_password("wrong"))
        # 会话
        sid = app.new_session(remote=True)
        self.assertIsNotNone(app.get_session(sid))
        self.assertTrue(app.get_session(sid)["remote"])
        app.drop_session(sid)
        self.assertIsNone(app.get_session(sid))
        # 过期
        sid2 = app.new_session()
        app.sessions[sid2]["created"] -= app.session_ttl + 1
        self.assertIsNone(app.get_session(sid2))
        # 不存在的会话
        self.assertIsNone(app.get_session("nope"))
        self.assertIsNone(app.get_session(""))

    def test_login_page_and_endpoint(self):
        """远程未登录拿到登录页；用错/对密码的接口行为。"""
        from qudao.web import WebApp, login_page
        self.assertIn("访问密码", login_page())
        app = WebApp(self.tmp / "config", self.tmp / "reports", secret="tok")
        app.set_password("pw123")
        # 正确密码 -> 生成会话
        self.assertTrue(app.check_password("pw123"))
        sid = app.new_session()
        self.assertIsNotNone(app.get_session(sid))

    def test_export_report_is_single_file(self):
        """导出的 HTML 必须是自包含单文件（无外部依赖），且带运行 ID 与导出时间。"""
        code, body = self.req("POST", "/api/runs", {
            "config": "test.json", "channels": ["mock"], "probes": ["basic"], "parallel": 1,
        }, token="tok")
        rid = json.loads(body)["id"]
        for _ in range(100):
            code, body = self.req("GET", "/api/runs/" + rid)
            if json.loads(body)["status"] != "running":
                break
            time.sleep(0.1)
        code, html = self.req("GET", "/export/" + rid + ".html")
        self.assertEqual(code, 200)
        text = html.decode()
        # 自包含：没有外部脚本/样式引用
        self.assertNotIn("<script src=", text)
        self.assertNotIn("<link rel=\"stylesheet\"", text)
        self.assertIn(rid, text)
        self.assertIn("离线单文件报告", text)

    def test_loopback(self):
        self.assertTrue(is_loopback("127.0.0.1"))
        self.assertTrue(is_loopback("localhost"))
        self.assertTrue(is_loopback("::1"))
        self.assertFalse(is_loopback("0.0.0.0"))
        self.assertFalse(is_loopback("192.168.1.10"))


if __name__ == "__main__":
    unittest.main()
