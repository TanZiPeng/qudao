"""模型清单/协议自动识别测试。"""
import threading
import unittest
from http.server import ThreadingHTTPServer

from qudao import models
from tools import mock_upstream


class TestNormalize(unittest.TestCase):
    def test_strip_endpoints(self):
        self.assertEqual(models.normalize_base("https://x/v1/chat/completions"), "https://x/v1")
        self.assertEqual(models.normalize_base("https://x/v1/models/"), "https://x/v1")
        self.assertEqual(models.normalize_base("https://x/api/v1/responses"), "https://x/api/v1")
        self.assertEqual(models.normalize_base("https://x"), "https://x")

    def test_invalid(self):
        with self.assertRaises(ValueError):
            models.normalize_base("ftp://x")

    def test_candidates(self):
        spec = {"base_url": "https://x"}
        self.assertEqual(models.candidate_models_urls(spec, "openai_chat"),
                         ["https://x/v1/models", "https://x/models"])
        spec = {"base_url": "https://x/v1"}
        self.assertEqual(models.candidate_models_urls(spec, "openai_chat"), ["https://x/v1/models"])
        spec = {"base_url": "https://x", "api_version": "2024-10-21"}
        self.assertTrue(any("/openai/deployments" in u for u in models.candidate_models_urls(spec, "azure_openai")))


class TestParse(unittest.TestCase):
    def test_openai(self):
        got = models.parse_models("openai_chat", {"data": [
            {"id": "gpt-x", "owned_by": "openai"}, {"id": "claude-x", "owned_by": "anthropic"}]})
        self.assertEqual([m["id"] for m in got], ["gpt-x", "claude-x"])
        self.assertEqual(got[1]["owned_by"], "anthropic")

    def test_gemini(self):
        got = models.parse_models("gemini", {"models": [
            {"name": "models/gemini-3-pro", "displayName": "Gemini 3 Pro"}]})
        self.assertEqual(got[0]["id"], "gemini-3-pro")
        self.assertEqual(got[0]["display_name"], "Gemini 3 Pro")

    def test_anthropic(self):
        got = models.parse_models("anthropic", {"data": [{"id": "claude-x", "display_name": "Claude X"}]})
        self.assertEqual(got[0]["display_name"], "Claude X")

    def test_azure(self):
        got = models.parse_models("azure_openai", {"value": [
            {"name": "dep1", "properties": {"model": {"name": "gpt-x", "publisher": "OpenAI"}}}]})
        self.assertEqual(got[0]["id"], "dep1")
        self.assertEqual(got[0]["provider_name"], "OpenAI")

    def test_bedrock(self):
        got = models.parse_models("bedrock", {"modelSummaries": [
            {"modelId": "us.anthropic.claude-x", "providerName": "Anthropic"}]})
        self.assertEqual(got[0]["id"], "us.anthropic.claude-x")
        self.assertEqual(got[0]["provider_name"], "Anthropic")


class TestDetect(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.srv = ThreadingHTTPServer(("127.0.0.1", 0), mock_upstream.H)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.port = cls.srv.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def spec(self, path, key="mock-key"):
        return {"base_url": f"http://127.0.0.1:{self.port}{path}", "api_key": key,
                "protocol": "auto", "timeout": 5}

    def test_auto_detect_openai(self):
        r = models.detect(self.spec("/good"))
        self.assertTrue(r["ok"], r["error"])
        self.assertEqual(r["protocol"], "openai_chat")
        self.assertEqual([m["id"] for m in r["models"]], ["mock-model"])
        self.assertTrue(r["channel"]["base_url"].endswith("/good/v1"))
        self.assertEqual(r["channel"]["path"], "/chat/completions")

    def test_mixed_model_list(self):
        r = models.detect(self.spec("/mixed"))
        self.assertTrue(r["ok"], r["error"])
        self.assertTrue(r["analysis"]["mixed"])
        self.assertEqual(set(r["analysis"]["vendors"]), {"openai", "anthropic", "google"})

    def test_wrong_key(self):
        r = models.detect(self.spec("/good", key="wrong"))
        self.assertFalse(r["ok"])
        self.assertTrue(any(a["status"] == 401 for a in r["attempts"]))


if __name__ == "__main__":
    unittest.main()
