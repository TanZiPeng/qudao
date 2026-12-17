"""离线单元测试：各协议的请求构造与响应解析。运行: python3 -m unittest discover tests"""
import binascii
import json
import struct
import unittest

from qudao.adapters import make_adapter
from qudao.adapters.bedrock import sigv4
from qudao.core import Call, Result
from qudao.probes.stream_tools import WEATHER

TOOL_MSGS = [{"role": "user", "content": "weather in Paris and Tokyo?"},
             {"role": "assistant", "content": "", "tool_calls": [
                 {"id": "a", "name": "get_weather", "arguments": {"city": "Paris"}},
                 {"id": "b", "name": "get_weather", "arguments": {"city": "Tokyo"}}]},
             {"role": "tool", "tool_call_id": "a", "name": "get_weather", "content": "23"},
             {"role": "tool", "tool_call_id": "b", "name": "get_weather", "content": "18"}]


def es_frame(event_type: str, payload: dict) -> bytes:
    """按 AWS event-stream 格式编码一帧（测试用）。"""
    def hdr(k, v):
        kb, vb = k.encode(), v.encode()
        return bytes([len(kb)]) + kb + b"\x07" + struct.pack(">H", len(vb)) + vb
    headers = hdr(":event-type", event_type) + hdr(":message-type", "event") + hdr(":content-type", "application/json")
    body = json.dumps(payload).encode()
    total = 12 + len(headers) + len(body) + 4
    prelude = struct.pack(">II", total, len(headers))
    prelude += struct.pack(">I", binascii.crc32(prelude))
    msg = prelude + headers + body
    return msg + struct.pack(">I", binascii.crc32(msg))


class FakeResp:
    def __init__(self, data):
        self.data = data

    def read1(self, n):
        out, self.data = self.data[:7], self.data[7:]  # 故意切碎，测试跨块拼帧
        return out


class T(unittest.TestCase):
    def test_anthropic_build(self):
        a = make_adapter({"protocol": "anthropic", "base_url": "https://x", "api_key": "k"})
        url, h, b = a.build("claude-x", Call(TOOL_MSGS, system="S", cache_system=True, stop=["9"],
                                             tools=[WEATHER], tool_choice={"name": "get_weather"}))
        self.assertEqual(url, "https://x/v1/messages")
        self.assertEqual(h["x-api-key"], "k")
        self.assertEqual(b["system"][0]["cache_control"], {"type": "ephemeral"})
        self.assertEqual(b["stop_sequences"], ["9"])
        self.assertEqual(b["tool_choice"], {"type": "tool", "name": "get_weather"})
        self.assertEqual(len(b["messages"]), 3)  # 两条工具结果合并成一条 user
        self.assertEqual([c["type"] for c in b["messages"][2]["content"]], ["tool_result", "tool_result"])

    def test_gemini_build_parse(self):
        g = make_adapter({"protocol": "gemini", "base_url": "https://g", "api_key": "k"})
        url, h, b = g.build("gemini-x", Call(TOOL_MSGS, max_tokens=50, stop=["9"], stream=True,
                                             tools=[WEATHER], tool_choice="required",
                                             json_schema={"name": "p", "schema": {"type": "object"}}))
        self.assertTrue(url.endswith("/v1beta/models/gemini-x:streamGenerateContent?alt=sse"))
        self.assertEqual(b["generationConfig"]["maxOutputTokens"], 50)
        self.assertEqual(b["toolConfig"]["functionCallingConfig"]["mode"], "ANY")
        self.assertEqual([c["role"] for c in b["contents"]], ["user", "model", "user"])
        r = Result()
        g.parse({"candidates": [{"content": {"parts": [{"functionCall": {"name": "get_weather", "args": {"city": "Paris"}},
                                                         "thoughtSignature": "sig"}]}, "finishReason": "STOP"}],
                 "usageMetadata": {"promptTokenCount": 10, "candidatesTokenCount": 5, "thoughtsTokenCount": 7,
                                   "cachedContentTokenCount": 4}}, r)
        self.assertEqual(r.finish_reason, "tool_calls")
        self.assertEqual((r.input_tokens, r.output_tokens, r.cached_tokens), (10, 12, 4))
        self.assertEqual(r.assistant_raw["parts"][0]["thoughtSignature"], "sig")

    def test_bedrock_stream(self):
        b = make_adapter({"protocol": "bedrock", "region": "us-west-2", "api_key": "ABSKx"})
        url, h, body = b.build("us.anthropic.claude:0", Call(TOOL_MSGS, tools=[WEATHER], tool_choice="auto", stream=True))
        self.assertEqual(url, "https://bedrock-runtime.us-west-2.amazonaws.com/model/us.anthropic.claude%3A0/converse-stream")
        self.assertEqual(h["Authorization"], "Bearer ABSKx")
        self.assertIn("toolResult", body["messages"][2]["content"][1])
        frames = (es_frame("messageStart", {"role": "assistant"})
                  + es_frame("contentBlockDelta", {"contentBlockIndex": 0, "delta": {"text": "Hi "}})
                  + es_frame("contentBlockStart", {"contentBlockIndex": 1, "start": {"toolUse": {"toolUseId": "t1", "name": "get_weather"}}})
                  + es_frame("contentBlockDelta", {"contentBlockIndex": 1, "delta": {"toolUse": {"input": "{\"city\":"}}})
                  + es_frame("contentBlockDelta", {"contentBlockIndex": 1, "delta": {"toolUse": {"input": "\"Paris\"}"}}})
                  + es_frame("messageStop", {"stopReason": "tool_use"})
                  + es_frame("metadata", {"usage": {"inputTokens": 9, "outputTokens": 3, "cacheReadInputTokens": 2}}))
        r, state = Result(), {}
        for ev in b.iter_events(FakeResp(frames)):
            b.on_event(ev, state, r)
        b.finalize(state, r)
        self.assertEqual(r.text, "Hi ")
        self.assertEqual(r.tool_calls[0]["arguments"], {"city": "Paris"})
        self.assertEqual((r.finish_reason, r.input_tokens, r.cached_tokens), ("tool_calls", 9, 2))

    def test_sigv4_shape(self):
        h = sigv4("https://bedrock-runtime.us-east-1.amazonaws.com/model/a%3A0/converse",
                  {"Content-Type": "application/json"}, b"{}", "AKIDEXAMPLE", "secret", "tok", "us-east-1")
        self.assertTrue(h["authorization"].startswith("AWS4-HMAC-SHA256 Credential=AKIDEXAMPLE/"))
        self.assertIn("SignedHeaders=content-type;host;x-amz-content-sha256;x-amz-date;x-amz-security-token", h["authorization"])

    def test_azure_url(self):
        a = make_adapter({"protocol": "azure_openai", "base_url": "https://r.openai.azure.com", "api_key": "k"})
        url, h, b = a.build("dep1", Call([{"role": "user", "content": "hi"}]))
        self.assertEqual(url, "https://r.openai.azure.com/openai/deployments/dep1/chat/completions?api-version=2024-10-21")
        self.assertEqual(h, {"api-key": "k"})
        self.assertNotIn("model", b)

    def test_openai_stream_tools(self):
        o = make_adapter({"protocol": "openai_chat", "base_url": "https://o", "api_key": "k"})
        r, st = Result(), {}
        for ev in [{"choices": [{"delta": {"tool_calls": [{"index": 0, "id": "c1", "function": {"name": "get_weather", "arguments": "{\"ci"}}]}}]},
                   {"choices": [{"delta": {"tool_calls": [{"index": 0, "function": {"arguments": "ty\":\"Paris\"}"}}]}, "finish_reason": "tool_calls"}]},
                   {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 2, "prompt_tokens_details": {"cached_tokens": 0}}}]:
            o.on_event(json.dumps(ev), st, r)
        o.finalize(st, r)
        self.assertEqual(r.tool_calls[0]["arguments"], {"city": "Paris"})
        self.assertEqual((r.finish_reason, r.output_tokens), ("tool_calls", 2))


if __name__ == "__main__":
    unittest.main()
