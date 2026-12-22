import io
import json
import unittest

from qudao.catalog import CATALOG
from qudao.core import Result
from qudao.evidence import evidence, profile_probe
from qudao.inspection import codec, inspect_resource
from qudao.performance import evaluate, measure
from qudao.transport import LimitedStream


class PerformanceTest(unittest.TestCase):
    def test_content_only_clock(self):
        def post(url, headers, payload, *, consume):
            text = payload["messages"][0]["content"].splitlines()[-1]
            events = [
                {"choices": [{"delta": {"role": "assistant"}}]},
                {"choices": [{"delta": {"reasoning_content": "thinking"}}]},
                {"choices": [{"delta": {"content": text[:30]}}]},
                {"choices": [{"delta": {"content": text[30:]}, "finish_reason": "stop"}]},
                {"choices": [], "usage": {"completion_tokens": 61,
                                         "completion_tokens_details": {"reasoning_tokens": 10}}},
            ]
            stream = io.BytesIO(b"".join(b"data: " + json.dumps(event).encode() + b"\n" for event in events))
            return consume(200, {"content-type": "text/event-stream; charset=utf-8"}, LimitedStream(stream, 4096))

        clock = iter([0, .1, .2, 1, 3, 4])
        result = measure(codec("chat", "https://example.org/v1", "test"), "chat", "gpt-4o",
                         post, set(), lambda: next(clock))
        self.assertEqual(result["ttft_ms"], 1000)
        self.assertEqual(result["chunks"], 2)
        self.assertEqual(result["tps"], 25)
        self.assertEqual(result["span_ms"], 2000)

    def test_p10_avg_p95_and_failures(self):
        rows = [dict(ttft_ms=index * 100, tps=index, incremental=True) for index in range(1, 21)]
        metrics, checks = evaluate(rows, CATALOG["azure"]["policy"])
        self.assertEqual(metrics["ttft_p10_ms"], 200)
        self.assertEqual(metrics["ttft_avg_ms"], 1050)
        self.assertEqual(metrics["ttft_p95_ms"], 1900)
        self.assertEqual(metrics["tps_p10"], 2)
        self.assertEqual([check["name"] for check in checks if not check["ok"]], ["输出速度 P10"])
        rows = [dict(error="HTTP 429"), dict(ttft_ms=4, tps=None, incremental=False)]
        metrics, checks = evaluate(rows, CATALOG["openai"]["policy"])
        self.assertEqual(metrics["stream_success"], 50)
        self.assertIsNone(metrics["tps_p10"])
        self.assertTrue(any(check.get("warning") for check in checks))
        self.assertFalse(all(check["ok"] for check in checks))

    def test_limit_and_schema_not_honored(self):
        def reply(url, headers, payload):
            text = payload["messages"][0]["content"].split()[-1]
            body = {"model": "gpt-4.1", "choices": [{"message": {"content": text}, "finish_reason": "stop"}]}
            return 200, {}, json.dumps(body).encode()
        policy = dict(CATALOG["openai"]["policy"], require_stream=False, require_tools=False,
                      require_multiturn=False, require_signature=False, require_params=False,
                      require_cutoff=False, require_identity=False)
        result = inspect_resource("openai", "chat", "https://api.openai.com", "gpt-4.1", "test", policy, reply)
        self.assertEqual(result["success"], 100)
        self.assertFalse(result["passed"])
        self.assertEqual([check["name"] for check in result["checks"] if not check["ok"]],
                         ["随机 JSON Schema 约束", "输出上限透传"])

    def test_evidence(self):
        self.assertEqual(profile_probe("us.anthropic.claude-sonnet-4-20250514-v1:0", "bedrock"), "stop")
        self.assertEqual(profile_probe("gemini-2.5-pro", "vertex"), "schema")
        self.assertIsNone(profile_probe("deployment-1", "azure"))
        data = {"id": "sensitive", "usage": {"total_tokens": 999}}
        observations = [({}, data, Result(input_tokens=3, output_tokens=2))] * 3
        checks = evidence("openai", "chat", "gpt-4o", observations)
        self.assertNotIn("sensitive", str(checks))
        self.assertTrue(any(not check["ok"] for check in checks))
        self.assertTrue(any(check.get("warning") for check in checks))

    def test_bound_stream(self):
        with self.assertRaises(ValueError):
            list(LimitedStream(io.BytesIO(b"x" * 64), 16))
        with self.assertRaises(ValueError):
            LimitedStream(io.BytesIO(b"x" * 64), 16).read1(64)
