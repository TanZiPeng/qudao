"""上游来源指纹库的离线测试：每个平台用一组典型观测，确认能被认出来。"""
import unittest

from qudao import fingerprints as fp
from qudao.core import Result


def obs(**kw):
    o = fp.new_obs()
    for k, v in kw.items():
        o[k].extend(v if isinstance(v, list) else [v])
    return o


class TestFingerprints(unittest.TestCase):
    def assertBest(self, o, family, want, min_conf=0.75):
        r = fp.detect(o, family)
        self.assertEqual(r["best"], want, r["ranking"])
        self.assertGreaterEqual(r["confidence"], min_conf)
        return r

    # ---- GPT ----
    def test_azure_via_relay(self):
        o = obs(stream=['{"id":"","choices":[],"prompt_filter_results":[{"prompt_index":0}]}'],
                msg_id="chatcmpl-AbCdEfGhIjKlMnOpQrStUvWxYz123", behavior="overhead_none")
        self.assertBest(o, "openai", "azure")

    def test_openai_official(self):
        o = obs(stream=['{"id":"chatcmpl-x","choices":[{"delta":{"content":"1"}}],"obfuscation":"aZ3"}'],
                body='{"id":"chatcmpl-x","service_tier":"default"}', header_name="openai-processing-ms")
        self.assertBest(o, "openai", "openai")

    # ---- Claude ----
    def test_bedrock_ids(self):
        self.assertBest(obs(msg_id="msg_bdrk_01ABCDEFGHIJKLMNOPQRSTUV", tool_id="toolu_bdrk_01XYZ"), "claude", "aws-bedrock")

    def test_vertex_claude(self):
        self.assertBest(obs(msg_id="msg_vrtx_01ABCDEFGHIJKLMNOPQRSTUV"), "claude", "google-vertex")

    def test_ccmax(self):
        o = obs(msg_id="msg_01ABCDEFGHIJKLMNOPQRSTUVWX", behavior="overhead_small",
                leak="```You are Claude Code, Anthropic's official CLI for Claude.```\nClaude Code")
        self.assertBest(o, "claude", "ccmax")

    def test_anthropic_api_key(self):
        o = obs(msg_id="msg_01ABCDEFGHIJKLMNOPQRSTUVWX", header_name="anthropic-ratelimit-requests-limit",
                behavior="overhead_none", leak="NONE\nplain API")
        self.assertBest(o, "claude", "anthropic")

    def test_kiro(self):
        o = obs(tool_id="tooluse_AbCdEf123", behavior=["invalid_param_accepted", "max_tokens_ignored"],
                leak="NONE\nI am Kiro, an AI assistant")
        self.assertBest(o, "claude", "kiro")

    def test_kiro_vs_bedrock_by_error(self):
        o = obs(error='{"message":"Improperly formed request.","reason":null}', tool_id="tooluse_x")
        self.assertBest(o, "claude", "kiro")

    def test_antigravity_claude(self):
        o = obs(leak="```You are Antigravity, a powerful agentic AI coding assistant designed by the Google Deepmind team```",
                behavior="overhead_large")
        self.assertBest(o, "claude", "antigravity")

    # ---- Gemini ----
    def test_vertex_gemini(self):
        o = obs(body='{"candidates":[],"usageMetadata":{"trafficType":"ON_DEMAND"},"createTime":"2026-12-01T00:00:00Z","responseId":"x"}')
        self.assertBest(o, "gemini", "google-vertex")

    def test_ai_studio(self):
        o = obs(body='{"candidates":[{"content":{}}],"usageMetadata":{},"modelVersion":"gemini-4","responseId":"abc"}',
                error='{"error":{"message":"API key not valid. Please pass a valid API key.","status":"INVALID_ARGUMENT"}}',
                behavior="overhead_none")
        self.assertBest(o, "gemini", "google-gemini")

    def test_antigravity_gemini_wrapper(self):
        o = obs(stream=['{"response":{"candidates":[{"content":{"parts":[{"text":"1"}]}}]},"traceId":"abc"}'],
                behavior="overhead_large", leak="You are Antigravity ...")
        self.assertBest(o, "gemini", "antigravity")

    # ---- 无法判定 ----
    def test_rebuilt_relay_unknown(self):
        r = fp.detect(obs(msg_id="chatcmpl-1b4e28ba-2fa1-11d2-883f-0016d3cca427"), "openai")
        self.assertEqual(r["best"], "unknown")
        self.assertTrue(r["relay_rebuilt"])

    def test_add_result(self):
        r = Result(ok=True, headers={"x-amzn-bedrock-invocation-latency": "120"},
                   raw={"id": "msg_bdrk_01abc", "type": "message"},
                   tool_calls=[{"id": "toolu_bdrk_01x", "name": "f"}], raw_events=["data"])
        o = fp.new_obs()
        fp.add_result(o, r)
        self.assertIn("msg_bdrk_01abc", o["msg_id"])
        self.assertBest(o, "claude", "aws-bedrock")

    def test_summary_mixed(self):
        checks = [{"id": "upstream.source", "detail": "d", "metrics": {
            "best": "azure", "label": "Azure OpenAI", "verdict": "混合", "confidence": 0.75,
            "mix": {"mixed": True, "dist": [
                {"platform": "azure", "label": "Azure OpenAI", "count": 5, "pct": 0.625},
                {"platform": "openai", "label": "OpenAI 官方 API", "count": 3, "pct": 0.375}]}}}]
        s = fp.summary_from_checks(checks)
        self.assertTrue(s["mixed"])
        self.assertEqual(s["label"], "混合：Azure OpenAI 62% / OpenAI 官方 API 38%")
        self.assertIsNone(fp.summary_from_checks([{"id": "basic.http"}]))

    def test_signature_ids_unique(self):
        ids = [s.id for s in fp.SIGNATURES]
        self.assertEqual(len(ids), len(set(ids)))
        for s in fp.SIGNATURES:
            for p in s.platforms:
                self.assertIn(p, fp.PLATFORMS, s.id)


if __name__ == "__main__":
    unittest.main()
