"""上游归属识别的离线测试。"""
import unittest

from qudao.providers import analyze_models, channel_analysis, classify, vendor_from_model


def info(headers, body, model, protocol="openai_chat", base=""):
    return classify(headers, body, model, protocol, base)


class TestProviderClassify(unittest.TestCase):
    def test_openai_official(self):
        r = info({}, {"id": "chatcmpl-1", "object": "chat.completion", "model": "gpt-x",
                      "usage": {"prompt_tokens": 1}}, "gpt-x", "openai_chat", "https://api.openai.com")
        self.assertEqual(r["platform"], "openai")
        self.assertEqual(r["vendor"], "openai")
        self.assertTrue(r["official"])
        # 只靠官方域名（协议/格式字段不再当平台证据）应有中等把握，不是 0.9
        self.assertGreaterEqual(r["confidence"], 0.7)

    def test_azure(self):
        r = info({"apim-request-id": "x", "x-ms-request-id": "y"},
                 {"id": "chatcmpl-2", "model": "gpt-x"}, "gpt-x", "azure_openai",
                 "https://r.openai.azure.com")
        self.assertEqual(r["platform"], "azure")
        self.assertTrue(r["official"])

    def test_anthropic(self):
        r = info({"anthropic-ratelimit-requests": "10"},
                 {"type": "message", "content": [{"type": "text", "text": "hi"}]},
                 "claude-sonnet-5-5", "anthropic", "https://api.anthropic.com")
        self.assertEqual((r["platform"], r["vendor"]), ("anthropic", "anthropic"))
        self.assertTrue(r["official"])

    def test_gemini(self):
        r = info({"x-goog-request-id": "x"}, {"candidates": [{"content": {"parts": [{"text": "hi"}]}}]},
                 "gemini-3-pro", "gemini", "https://generativelanguage.googleapis.com")
        self.assertEqual(r["platform"], "google-gemini")
        self.assertEqual(r["vendor"], "google")

    def test_vertex(self):
        r = info({}, {}, "publishers/google/models/gemini-3-pro", "gemini",
                 "https://us-central1-aiplatform.googleapis.com")
        self.assertEqual(r["platform"], "google-vertex")
        self.assertEqual(r["vendor"], "google")

    def test_bedrock(self):
        r = info({"x-amzn-requestid": "x"}, {}, "us.anthropic.claude-sonnet-5-5-v1:0",
                 "bedrock", "https://bedrock-runtime.us-east-1.amazonaws.com")
        self.assertEqual(r["platform"], "aws-bedrock")
        self.assertEqual(r["vendor"], "anthropic")

    def test_ccmax_feature(self):
        r = info({}, {}, "gpt-x", "openai_chat", "https://api.ccmax.example.com")
        self.assertEqual(r["platform"], "ccmax")
        self.assertFalse(r["official"])
        self.assertTrue(r["relay"])

    def test_reverse_feature(self):
        r = info({"cf_clearance": "abc", "server": "cloudflare"}, {"id": "chatcmpl-1"}, "gpt-x",
                 "openai_chat", "https://some-relay.example.com")
        self.assertEqual(r["platform"], "reverse")
        self.assertTrue(r["reverse"])

    def test_plain_relay(self):
        r = info({"server": "nginx"}, {"id": "chatcmpl-1", "model": "gpt-x"}, "gpt-x",
                 "openai_chat", "https://relay.example.com")
        self.assertEqual(r["platform"], "relay")
        self.assertFalse(r["official"])
        self.assertTrue(r["relay"])

    def test_vendor_model_prefixes(self):
        self.assertEqual(vendor_from_model("claude-sonnet-5-5"), "anthropic")
        self.assertEqual(vendor_from_model("gemini-3-pro"), "google")
        self.assertEqual(vendor_from_model("deepseek-chat"), "deepseek")
        self.assertEqual(vendor_from_model("qwen-max"), "alibaba")
        self.assertEqual(vendor_from_model("glm-5"), "zhipu")
        self.assertEqual(vendor_from_model("grok-4"), "xai")
        self.assertEqual(vendor_from_model("us.meta.llama-4-70b-v1:0"), "meta")


class TestMixed(unittest.TestCase):
    def test_model_list_mixed(self):
        a = analyze_models([
            {"id": "gpt-x", "owned_by": "openai"},
            {"id": "claude-x", "owned_by": "anthropic"},
            {"id": "gemini-x", "owned_by": "google"},
        ], {"server": "nginx"}, "https://relay.example.com")
        self.assertTrue(a["mixed"])
        self.assertEqual(set(a["vendors"]), {"openai", "anthropic", "google"})
        self.assertIn("3 家厂商", a["mixed_detail"])

    def test_owned_by_conflict_is_suspicious(self):
        a = analyze_models([{"id": "claude-x", "owned_by": "openai"}], {}, "https://relay.example.com")
        self.assertTrue(a["suspicious"])

    def test_channel_analysis_mixed_platforms(self):
        s = channel_analysis([
            {"platform": "openai", "vendor": "openai"},
            {"platform": "aws-bedrock", "vendor": "anthropic"},
        ])
        self.assertTrue(s["mixed"])
        self.assertIn("OpenAI", s["vendor_labels"])
        self.assertIn("Anthropic", s["vendor_labels"])

    def test_channel_analysis_single(self):
        s = channel_analysis([{"platform": "openai", "vendor": "openai"}])
        self.assertFalse(s["mixed"])
        self.assertTrue(s["official"])


if __name__ == "__main__":
    unittest.main()
