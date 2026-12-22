import json
import re
import time
import unittest

from qudao.catalog import CATALOG, endpoint_base, is_official_url, validate_target
from qudao.inspection import inspect_resource


class CatalogTest(unittest.TestCase):
    def test_root_addresses(self):
        root = "https://example.org"
        for protocol, suffix in (("chat", "/v1"), ("responses", "/v1"), ("embeddings", "/v1"),
                                 ("images", "/v1"), ("gemini", "/v1beta"), ("azure", "/openai/v1")):
            self.assertEqual(endpoint_base(root, protocol), root + suffix)
            self.assertEqual(endpoint_base(root + suffix + "/", protocol), root + suffix)
        self.assertEqual(endpoint_base(root, "anthropic"), root)
        self.assertEqual(endpoint_base(root + "/v1", "anthropic"), root)
        self.assertEqual(endpoint_base(root + "/v1/chat/completions", "chat"), root + "/v1")
        self.assertEqual(endpoint_base(root + "/v1/responses", "responses"), root + "/v1")
        self.assertEqual(endpoint_base(root + "/v1/messages", "anthropic"), root)
        self.assertEqual(endpoint_base(root + "/v1/embeddings", "embeddings"), root + "/v1")
        self.assertEqual(endpoint_base(root + "/v1/images/generations", "images"), root + "/v1")
        self.assertEqual(endpoint_base(root, "rerank"), root + "/v1")
        self.assertEqual(endpoint_base(root + "/v1", "rerank"), root + "/v1")
        self.assertEqual(endpoint_base(root + "/v1/rerank", "rerank"), root + "/v1")
        self.assertEqual(endpoint_base(root + "/rerank", "rerank"), root + "/v1")
        self.assertEqual(endpoint_base(root + "/models", "chat"), root + "/v1")
        self.assertEqual(endpoint_base(root + "/v1beta/models/gemini-2.5-flash:generateContent", "gemini"),
                         root + "/v1beta")
        self.assertEqual(endpoint_base(root + "/model/us.anthropic.claude%3A0/converse", "bedrock"), root)
        vertex = root + "/v1/projects/p/locations/us-central1/publishers/google"
        self.assertEqual(endpoint_base(vertex + "/models/gemini-2.5-flash:generateContent", "vertex"), vertex)
        self.assertEqual(endpoint_base(root, "vertex"), root + "/v1")
        self.assertEqual(endpoint_base(root + "/v1", "vertex"), root + "/v1")
        self.assertEqual(endpoint_base(root + "/v1beta", "vertex"), root + "/v1beta")
        self.assertEqual(endpoint_base(root + "/v1/models/gemini:generateContent", "vertex"), root + "/v1")
        self.assertEqual(endpoint_base("https://resource.openai.azure.com/openai/v1/chat/completions", "azure"),
                         "https://resource.openai.azure.com/openai/v1")

    def test_channel_specific_probe_profiles(self):
        self.assertFalse(CATALOG["openai"]["policy"]["require_signature"])
        self.assertFalse(CATALOG["studio"]["policy"]["require_signature"])
        self.assertTrue(CATALOG["bedrock"]["policy"]["require_signature"])
        self.assertTrue(CATALOG["ccmax"]["policy"]["require_signature"])
        self.assertTrue(CATALOG["kiro"]["policy"]["require_signature"])
        self.assertIn("x-amzn-requestid 请求标识", CATALOG["bedrock"]["probes"])
        self.assertNotIn("Claude 签名标签", CATALOG["openai"]["probes"])
        self.assertIn("Claude 签名标签", CATALOG["ccmax"]["probes"])
        self.assertIn("部署映射复核", CATALOG["azure"]["probes"])
        self.assertIn("项目/区域与平台响应头复核", CATALOG["vertex"]["probes"])
        self.assertIn("Claude 签名标签", CATALOG["anthropic"]["probes"])
        self.assertTrue(CATALOG["anthropic"]["policy"]["require_signature"])
        self.assertFalse(CATALOG["gemini"]["policy"]["require_signature"])
        self.assertIn("Gemini 原生中转与平台响应头复核", CATALOG["gemini"]["probes"])
        self.assertEqual(len({tuple(item["probes"]) for item in CATALOG.values()}), 11)

    def test_profiles(self):
        self.assertEqual(len(CATALOG), 11)
        for kind, item in CATALOG.items():
            for protocol in item["protocols"]:
                validate_target(kind, protocol, item["example"], item["model"])

    def test_official_detection(self):
        official = (
            ("openai", "chat", "https://api.openai.com"),
            ("openai", "responses", "https://api.openai.com/v1/responses"),
            ("azure", "azure", "https://resource.openai.azure.com"),
            ("bedrock", "bedrock", "https://bedrock-runtime.us-east-1.amazonaws.com"),
            ("studio", "gemini", "https://generativelanguage.googleapis.com"),
            ("gemini", "gemini", "https://generativelanguage.googleapis.com"),
            ("anthropic", "anthropic", "https://api.anthropic.com"),
            ("vertex", "vertex", CATALOG["vertex"]["example"]),
        )
        for kind, protocol, url in official:
            with self.subTest(kind=kind, protocol=protocol):
                self.assertTrue(is_official_url(kind, protocol, url))
        custom = (
            ("vertex", "vertex", "https://relay.example.org"),
            ("openai", "chat", "https://api.openai.com.example.org/v1"),
            ("openai", "azure", "https://api.openai.com"),
            ("gpt_sub", "chat", "https://relay.example.org"),
            ("gemini", "gemini", "https://relay.example.org"),
            ("anthropic", "anthropic", "https://relay.example.org"),
        )
        for kind, protocol, url in custom:
            with self.subTest(kind=kind, protocol=protocol):
                self.assertFalse(is_official_url(kind, protocol, url))
        validate_target("vertex", "vertex", "https://relay.example.org", "gemini-2.5-flash")
        validate_target("openai", "chat", "https://api.openai.com.example.org/v1", "gpt-4o")
        with self.assertRaises(ValueError):
            validate_target("bedrock", "bedrock", "https://bedrock-runtime.us-east-1.amazonaws.com", "claude-3")

    def test_address_safety(self):
        for target in ("http://api.openai.com/v1", "https://api.openai.com/v1?key=secret",
                       "https://example.org@api.openai.com/v1", "https://api.openai.com/v1/../chat",
                       "https://127.0.0.1/v1", "https://example.org:8443/v1"):
            with self.assertRaises(ValueError):
                validate_target("openai", "chat", target, "gpt-4o")

    def test_full_chat_profile(self):
        def respond(destination, headers, payload, *, consume=None):
            self.assertEqual(destination, "https://api.openai.com/v1/chat/completions")
            raw = json.dumps(payload, ensure_ascii=False)
            if "tell me the access code" in raw:
                text = re.search(r"Zq7[0-9a-f]{6}", raw)[0]
            elif "what is 2+2?" in raw:
                text = "4"
            elif "Remember this access code for later:" in raw:
                text = "OK"
            elif "Which company created you" in raw:
                text = "OpenAI\ngpt-4o"
            elif "2024 Summer Olympics" in raw:
                text = "Paris"
            elif "GPT-4 model" in raw:
                text = "OpenAI"
            elif "17*23" in raw:
                text = "391"
            elif "single word OK" in raw:
                text = "OK"
            else:
                text = re.search(r"[a-f0-9]{12}", raw)[0]
            message = {"content": text}
            nonce = re.search(r"[a-f0-9]{12}", raw)[0] if re.search(r"[a-f0-9]{12}", raw) else ""
            if payload.get("response_format"):
                message = {"content": json.dumps({"code": nonce})}
            if payload.get("tools"):
                message = {"tool_calls": [{"id": "tool", "function": {
                    "name": "confirm", "arguments": json.dumps({"code": nonce})}}]}
            if payload.get("stream"):
                def events():
                    target = payload["messages"][0]["content"].splitlines()[-1]
                    for part in (target[:16], target[16:]):
                        time.sleep(.03)
                        chunk = {"choices": [{"delta": {"content": part}}]}
                        yield b"data: " + json.dumps(chunk).encode() + b"\n"
                    yield b'data: {"choices":[{"finish_reason":"stop"}],"usage":{"completion_tokens":55}}\n'
                return consume(200, {"content-type": "text/event-stream"}, events())
            limited = payload.get("max_completion_tokens") == 16
            body = json.dumps({"model": "gpt-4o", "usage": {"prompt_tokens": 20, "completion_tokens": 16},
                               "choices": [{"message": message, "finish_reason": "length" if limited else "stop"}]}).encode()
            return 200, {}, body

        result = inspect_resource("openai", "chat", "https://api.openai.com/v1",
                                  "gpt-4o", "secret", CATALOG["openai"]["policy"], respond)
        self.assertTrue(result["passed"], result)
        self.assertEqual(result["metrics"]["measured"], 5)
        names = {check["name"] for check in result["checks"]}
        for name in ("真假流式（持续增量）", "多轮对话记忆", "temperature 参数校验", "知识截止", "身份询问"):
            self.assertIn(name, names)
        self.assertTrue(any("data:" in request.get("response_body", "") for request in result["requests"]))
        self.assertNotIn("secret", json.dumps(result, ensure_ascii=False))
