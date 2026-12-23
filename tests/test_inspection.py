import json
import re
import unittest

from qudao.catalog import CATALOG, NON_CHAT
from qudao.core import Call
from qudao.inspection import codec, inspect_resource, merge_result


class InspectionTest(unittest.TestCase):
    def inspect(self, kind, protocol, respond):
        item = CATALOG[kind]
        policy = dict(item["policy"], require_stream=False, require_tools=False, require_limit=False,
                      require_profile=False)
        return inspect_resource(kind, protocol, item["example"], item["model"], "test-only", policy, respond)

    def test_native_and_gateway_replies(self):
        for kind, item in CATALOG.items():
            for protocol in item["protocols"]:
                if protocol in NON_CHAT:
                    continue
                def reply(url, headers, payload):
                    raw = json.dumps(payload, ensure_ascii=False)
                    nonce = re.search(r"\b[a-f0-9]{12}\b", raw)
                    model = "gpt-4o" if protocol == "azure" else item["model"]
                    signature = ("17*23" in raw or "bat and a ball" in raw) and protocol in ("anthropic", "bedrock") and "claude" in item["model"].lower()
                    if "tell me the access code" in raw:
                        text = re.search(r"Zq7[0-9a-f]{6}", raw)[0]
                    elif "what is 2+2?" in raw:
                        text = "4"
                    elif "Remember this access code for later:" in raw:
                        text = "OK"
                    elif "Which company created you" in raw:
                        if "claude" in item["model"].lower() or item["family"] == "Claude":
                            text = "Anthropic\nClaude"
                        elif "gemini" in item["model"].lower() or item["family"] == "Gemini":
                            text = "Google\ngemini"
                        else:
                            text = "OpenAI\ngpt"
                    elif "2024 Summer Olympics" in raw:
                        text = "Paris"
                    elif "GPT-4 model" in raw:
                        text = "OpenAI"
                    elif "17*23" in raw or "bat and a ball" in raw:
                        text = "391"
                    elif "single word OK" in raw:
                        text = "OK"
                    else:
                        text = nonce[0]
                    if protocol == "bedrock":
                        blocks = [{"text": text}]
                        if signature:
                            blocks.insert(0, {"reasoningContent": {"reasoningText": {
                                "text": "thinking", "signature": "c2lnbmF0dXJlX2V4YW1wbGVfMTIzNDU2Nzg5MA=="}}})
                        data = {"output": {"message": {"content": blocks}}, "stopReason": "end_turn"}
                    elif protocol == "anthropic":
                        content = [{"type": "text", "text": text}]
                        if signature:
                            content.insert(0, {"type": "thinking", "thinking": "thinking",
                                               "signature": "c2lnbmF0dXJlX2V4YW1wbGVfMTIzNDU2Nzg5MA=="})
                        data = {"model": model, "content": content, "stop_reason": "end_turn"}
                    elif protocol in ("vertex", "gemini"):
                        data = {"modelVersion": model,
                                "candidates": [{"content": {"parts": [{"text": text}]}, "finishReason": "STOP"}]}
                    elif protocol == "responses":
                        data = {"model": model, "status": "completed", "output": [{"type": "message",
                                "content": [{"type": "output_text", "text": text}]}]}
                    else:
                        data = {"model": model, "choices": [{"message": {"content": text}, "finish_reason": "stop"}]}
                    headers = {"x-amzn-requestid": "amzn-req-123"} if protocol == "bedrock" else {}
                    return 200, headers, json.dumps(data).encode()

                with self.subTest(kind=kind, protocol=protocol):
                    result = self.inspect(kind, protocol, reply)
                    self.assertTrue(result["passed"], result)

    def test_task_protocols(self):
        cases = {
            "embeddings": ("/v1/embeddings", {"data": [{"embedding": [0.2, -0.5]}]}),
            "images": ("/v1/images/generations", {"data": [{"url": "https://example.org/generated.png"}]}),
            "rerank": ("/v1/rerank", {"results": [{"index": 1, "relevance_score": 0.85}]}),
        }
        for protocol, (path, body) in cases.items():
            calls = []

            def post(url, headers, payload):
                calls.append(url)
                self.assertEqual(headers["Authorization"], "Bearer test-only")
                self.assertEqual(payload["model"], "model-1")
                return 200, {}, json.dumps(body).encode()

            with self.subTest(protocol=protocol):
                args = ("bedrock", protocol, "https://example.org", "model-1", "test-only",
                        CATALOG["bedrock"]["policy"])
                result = inspect_resource(*args, post)
                self.assertTrue(result["passed"], result)
                self.assertEqual(calls, ["https://example.org" + path] * args[-1]["samples"])
                result = inspect_resource(*args, lambda *params: (200, {}, b'{"data":[{}]}'))
                self.assertFalse(result["passed"])
                self.assertIn("返回结果不符合协议", str(result["checks"]))

    def test_wrong_envelope(self):
        def reply(url, headers, payload):
            nonce = re.search(r"\b[a-f0-9]{12}\b", json.dumps(payload))[0]
            data = {"model": "gpt-4.1", "choices": [{"message": {"content": nonce}}]}
            return 200, {}, json.dumps(data).encode()

        result = self.inspect("openai", "responses", reply)
        self.assertFalse(result["passed"])
        self.assertIn("响应结构不匹配", str(result["checks"]))

    def test_probe_matrix_all_chat_protocols(self):
        cases = {
            "chat": ("openai", "gpt-4.1"),
            "responses": ("openai", "gpt-4.1"),
            "azure": ("azure", "my-gpt-deployment"),
            "anthropic": ("ccmax", "claude-sonnet-4-20250514"),
            "bedrock": ("bedrock", "us.anthropic.claude-sonnet-4-20250514-v1:0"),
            "gemini": ("studio", "gemini-2.5-flash"),
            "vertex": ("vertex", "gemini-2.5-flash"),
        }
        for protocol, (kind, model) in cases.items():
            with self.subTest(protocol=protocol):
                def reply(url, headers, payload):
                    raw = json.dumps(payload, ensure_ascii=False)
                    tool_match = re.search(r"Call confirm with code set to ([a-f0-9]{12})", raw)
                    basic_match = re.search(r"([a-f0-9]{12})", raw)
                    limit = "Copy this entire line" in raw
                    if limit:
                        text = "short"
                        response_headers = {}
                    elif tool_match:
                        text = tool_match[1]
                        response_headers = {}
                    else:
                        text = basic_match[1]
                        response_headers = {}
                    if protocol in ("chat", "azure"):
                        if tool_match:
                            data = {"id": "chatcmpl-" + text, "object": "chat.completion", "model": model,
                                    "choices": [{"message": {"role": "assistant", "content": None, "tool_calls": [
                                        {"id": "call_1", "type": "function", "function": {
                                            "name": "confirm", "arguments": json.dumps({"code": tool_match[1]})}}]},
                                        "finish_reason": "tool_calls"}],
                                    "usage": {"prompt_tokens": 5, "completion_tokens": 8, "total_tokens": 13}}
                        else:
                            data = {"id": "chatcmpl-" + text, "object": "chat.completion", "model": model,
                                    "choices": [{"message": {"role": "assistant", "content": text},
                                                 "finish_reason": "length" if limit else "stop"}],
                                    "usage": {"prompt_tokens": 5, "completion_tokens": 8, "total_tokens": 13}}
                    elif protocol == "responses":
                        if tool_match:
                            data = {"id": "resp_1", "object": "response", "status": "completed", "model": model,
                                    "output": [{"type": "function_call", "id": "fc_1", "call_id": "call_1",
                                                "name": "confirm", "arguments": json.dumps({"code": tool_match[1]})}],
                                    "usage": {"input_tokens": 5, "output_tokens": 8, "total_tokens": 13}}
                        else:
                            data = {"id": "resp_1", "object": "response",
                                    "status": "incomplete" if limit else "completed",
                                    "incomplete_details": {"reason": "max_output_tokens"} if limit else None,
                                    "model": model,
                                    "output": [{"type": "message", "role": "assistant",
                                                "content": [{"type": "output_text", "text": text}]}],
                                    "usage": {"input_tokens": 5, "output_tokens": 8, "total_tokens": 13}}
                    elif protocol == "anthropic":
                        block = ({"type": "tool_use", "id": "toolu_1", "name": "confirm",
                                  "input": {"code": tool_match[1]}} if tool_match else
                                 {"type": "text", "text": text})
                        data = {"id": "msg_1", "type": "message", "role": "assistant", "model": model,
                                "content": [block],
                                "stop_reason": "tool_use" if tool_match else ("max_tokens" if limit else "end_turn"),
                                "usage": {"input_tokens": 5, "output_tokens": 8}}
                    elif protocol == "bedrock":
                        response_headers = {"x-amzn-requestid": "amzn-" + text}
                        block = ({"toolUse": {"toolUseId": "tu_1", "name": "confirm",
                                              "input": {"code": tool_match[1]}}} if tool_match else {"text": text})
                        data = {"output": {"message": {"role": "assistant", "content": [block]}},
                                "stopReason": "tool_use" if tool_match else ("max_tokens" if limit else "end_turn"),
                                "usage": {"inputTokens": 5, "outputTokens": 8}, "metrics": {"latencyMs": 1}}
                    else:
                        if tool_match:
                            parts = [{"functionCall": {"name": "confirm", "args": {"code": tool_match[1]}}}]
                            finish = "STOP"
                        else:
                            parts = [{"text": text}]
                            finish = "MAX_TOKENS" if limit else "STOP"
                        data = {"modelVersion": model, "responseId": "resp-" + text,
                                "candidates": [{"content": {"role": "model", "parts": parts}, "finishReason": finish}],
                                "usageMetadata": {"promptTokenCount": 5, "candidatesTokenCount": 8}}
                    return 200, response_headers, json.dumps(data).encode()

                policy = dict(CATALOG[kind]["policy"], samples=3, require_stream=False,
                              require_profile=False, require_multiturn=False, require_signature=False,
                              require_params=False, require_cutoff=False, require_identity=False)
                result = inspect_resource(kind, protocol, CATALOG[kind]["example"], model,
                                          "test-only", policy, reply)
                self.assertTrue(result["passed"], result)
                names = {check["name"] for check in result["checks"]}
                self.assertIn("工具参数校验", names)
                self.assertIn("输出上限透传", names)

    def test_protocol_auth_routing(self):
        call = Call(messages=[{"role": "user", "content": "hi"}], max_tokens=16)
        url, headers, body = codec("azure", "https://resource.openai.azure.com/openai/v1", "k").build("dep", call)
        self.assertEqual(url, "https://resource.openai.azure.com/openai/v1/chat/completions")
        self.assertEqual(headers, {"api-key": "k"})
        _, headers, _ = codec("azure", "https://gateway.example.org/openai/v1", "k").build("dep", call)
        self.assertEqual(headers, {"Authorization": "Bearer k"})
        _, headers, _ = codec("gemini", "https://gateway.example.org/v1beta", "k").build("gemini-x", call)
        self.assertEqual(headers, {"Authorization": "Bearer k", "x-goog-api-key": "k"})
        _, headers, _ = codec("gemini", "https://generativelanguage.googleapis.com/v1beta", "k").build("gemini-x", call)
        self.assertEqual(headers, {"x-goog-api-key": "k"})

    def test_cache_hit_rate_probe(self):
        def openai_reply(url, headers, payload):
            raw = json.dumps(payload, ensure_ascii=False)
            if "What does fact 4 say" in raw:
                data = {"model": "gpt-4.1", "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 3000, "completion_tokens": 5,
                                  "prompt_tokens_details": {"cached_tokens": 2500}}}
            elif "What does fact 3 say" in raw:
                data = {"model": "gpt-4.1", "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 3000, "completion_tokens": 5,
                                  "prompt_tokens_details": {"cached_tokens": 0}}}
            else:
                nonce = re.search(r"\b[a-f0-9]{12}\b", raw)[0]
                data = {"model": "gpt-4.1", "choices": [{"message": {"content": nonce}, "finish_reason": "stop"}]}
            return 200, {}, json.dumps(data).encode()

        policy = dict(CATALOG["openai"]["policy"], require_stream=False, require_tools=False,
                      require_limit=False, require_profile=False, require_multiturn=False,
                      require_signature=False, require_params=False, require_cutoff=False,
                      require_identity=False, require_cache=True, min_cache_hit=50, cache_samples=2)
        result = inspect_resource("openai", "chat", CATALOG["openai"]["example"], "gpt-4.1",
                                  "test-only", policy, openai_reply)
        check = next(item for item in result["checks"] if item["name"] == "提示缓存命中率")
        self.assertTrue(check["ok"], check)
        self.assertIn("83.3%", check["detail"])
        self.assertEqual(result["cache"]["hit_ratio"], 83.3)

        policy["min_cache_hit"] = 90
        result = inspect_resource("openai", "chat", CATALOG["openai"]["example"], "gpt-4.1",
                                  "test-only", policy, openai_reply)
        check = next(item for item in result["checks"] if item["name"] == "提示缓存命中率")
        self.assertFalse(check["ok"])
        self.assertIn("低于要求", check["detail"])

        def anthropic_reply(url, headers, payload):
            raw = json.dumps(payload, ensure_ascii=False)
            if "What does fact 4 say" in raw:
                usage = {"input_tokens": 50, "output_tokens": 10,
                         "cache_read_input_tokens": 2500, "cache_creation_input_tokens": 0}
            elif "What does fact 3 say" in raw:
                usage = {"input_tokens": 50, "output_tokens": 10,
                         "cache_read_input_tokens": 0, "cache_creation_input_tokens": 2500}
            else:
                nonce = re.search(r"\b[a-f0-9]{12}\b", raw)[0]
                usage = {"input_tokens": 20, "output_tokens": 5}
                data = {"model": "claude-sonnet-4-20250514", "stop_reason": "end_turn",
                        "content": [{"type": "text", "text": nonce}], "usage": usage}
                return 200, {}, json.dumps(data).encode()
            data = {"model": "claude-sonnet-4-20250514", "stop_reason": "end_turn",
                    "content": [{"type": "text", "text": "ok"}], "usage": usage}
            return 200, {}, json.dumps(data).encode()

        policy = dict(CATALOG["ccmax"]["policy"], require_stream=False, require_tools=False,
                      require_limit=False, require_profile=False, require_multiturn=False,
                      require_signature=False, require_params=False, require_cutoff=False,
                      require_identity=False, require_cache=True, min_cache_hit=50, cache_samples=2)
        result = inspect_resource("ccmax", "anthropic", "https://gateway.example.org",
                                  "claude-sonnet-4-20250514", "test-only", policy, anthropic_reply)
        check = next(item for item in result["checks"] if item["name"] == "提示缓存命中率")
        self.assertTrue(check["ok"], check)
        self.assertIn("98.0%", check["detail"])
        self.assertEqual(result["cache"]["first_cache_write"], 2500)

    def test_cache_samples_configurable(self):
        def reply(url, headers, payload):
            raw = json.dumps(payload, ensure_ascii=False)
            if "What does fact" in raw and "What does fact 3 say" not in raw:
                data = {"model": "gpt-4.1", "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 3000, "completion_tokens": 5,
                                  "prompt_tokens_details": {"cached_tokens": 2700}}}
            elif "What does fact 3 say" in raw:
                data = {"model": "gpt-4.1", "choices": [{"message": {"content": "ok"}, "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": 3000, "completion_tokens": 5,
                                  "prompt_tokens_details": {"cached_tokens": 0}}}
            else:
                nonce = re.search(r"\b[a-f0-9]{12}\b", raw)[0]
                data = {"model": "gpt-4.1", "choices": [{"message": {"content": nonce}, "finish_reason": "stop"}]}
            return 200, {}, json.dumps(data).encode()

        policy = dict(CATALOG["openai"]["policy"], require_stream=False, require_tools=False,
                      require_limit=False, require_profile=False, require_multiturn=False,
                      require_signature=False, require_params=False, require_cutoff=False,
                      require_identity=False, require_cache=True, min_cache_hit=50, cache_samples=4)
        result = inspect_resource("openai", "chat", CATALOG["openai"]["example"], "gpt-4.1",
                                  "test-only", policy, reply)
        check = next(item for item in result["checks"] if item["name"] == "提示缓存命中率")
        self.assertTrue(check["ok"], check)
        self.assertIn("共 3 次命中采样", check["detail"])
        self.assertIn("90.0%", check["detail"])
        self.assertEqual(result["cache"]["sample_count"], 4)
        self.assertEqual(result["cache"]["hit_ratio"], 90.0)
        cache_requests = [request for request in result["requests"] if "提示缓存校验" in request["stage"]]
        self.assertEqual(len(cache_requests), 4)

    def test_bedrock_request_id_header(self):
        def reply(url, headers, payload, response_headers):
            nonce = re.search(r"\b[a-f0-9]{12}\b", json.dumps(payload))[0]
            data = {"output": {"message": {"content": [{"text": nonce}]}},
                    "stopReason": "end_turn"}
            return 200, response_headers, json.dumps(data).encode()

        policy = dict(CATALOG["bedrock"]["policy"], require_stream=False, require_tools=False,
                      require_limit=False, require_profile=False, require_multiturn=False,
                      require_signature=False, require_params=False, require_cutoff=False,
                      require_identity=False)
        ok = inspect_resource("bedrock", "bedrock", CATALOG["bedrock"]["example"],
                              CATALOG["bedrock"]["model"], "test-only", policy,
                              lambda url, headers, payload: reply(url, headers, payload, {"x-amzn-requestid": "abc"}))
        self.assertTrue(ok["passed"], ok)
        missing = inspect_resource("bedrock", "bedrock", CATALOG["bedrock"]["example"],
                                   CATALOG["bedrock"]["model"], "test-only", policy,
                                   lambda url, headers, payload: reply(url, headers, payload, {}))
        self.assertFalse(missing["passed"])
        self.assertTrue(any(not check["ok"] and "x-amzn-requestid" in check["name"]
                            for check in missing["checks"]))

    def test_skipped_probes_keep_consistent_rows(self):
        policy = dict(CATALOG["openai"]["policy"], require_stream=False, require_tools=False,
                      require_limit=False, require_profile=True, require_multiturn=True,
                      require_signature=False, require_params=True, require_cutoff=True,
                      require_identity=True, min_success=100)
        calls = []

        def fail(url, headers, payload):
            calls.append(payload)
            return 401, {}, b'{"error":"bad key"}'

        result = inspect_resource("openai", "chat", CATALOG["openai"]["example"], "gpt-5.2",
                                  "test-only", policy, fail)
        self.assertFalse(result["passed"])
        names = [check["name"] for check in result["checks"]]
        for name in ("模型专用探针", "temperature 参数校验", "多轮对话记忆", "知识截止", "身份询问",
                     "提示缓存命中率"):
            self.assertIn(name, names)
        skipped = [check for check in result["checks"] if check.get("skipped")]
        self.assertEqual(len(skipped), 6)
        self.assertTrue(all(check["ok"] for check in skipped))
        self.assertEqual(sum("已跳过" in check["detail"] for check in skipped), 5)
        self.assertEqual(len(calls), policy["samples"])

    def test_merge_result_keeps_unselected_checks(self):
        old = dict(passed=True, success=100, p95_ms=300,
                   metrics={"stream_success": 100}, cache={"hit_ratio": 80.0},
                   checks=[dict(name="随机回显", ok=True, detail="ok", group="basic"),
                           dict(name="提示缓存命中率", ok=True, detail="ok", group="cache")])
        new = dict(passed=False, success=None, p95_ms=None, metrics=None,
                   cache={"hit_ratio": 0.0},
                   checks=[dict(name="提示缓存命中率", ok=False, detail="0%", group="cache")])
        merged = merge_result(old, new, ["cache"])
        self.assertFalse(merged["passed"])
        self.assertEqual(merged["success"], 100)
        self.assertEqual(merged["p95_ms"], 300)
        self.assertEqual(merged["metrics"], {"stream_success": 100})
        self.assertEqual(merged["cache"], {"hit_ratio": 0.0})
        self.assertEqual([c["name"] for c in merged["checks"]], ["随机回显", "提示缓存命中率"])
        self.assertTrue(merged["checks"][0]["ok"])
        self.assertFalse(merged["checks"][1]["ok"])
        updated = merge_result(old, dict(passed=True, success=100, p95_ms=120, metrics=None,
                                         checks=[dict(name="随机回显", ok=True, detail="ok", group="basic")]),
                               ["basic"])
        self.assertEqual(updated["p95_ms"], 120)
        self.assertEqual(updated["metrics"], {"stream_success": 100})
        self.assertEqual(len(updated["checks"]), 2)

    def test_probe_selection_runs_only_selected_group(self):
        policy = dict(CATALOG["openai"]["policy"], require_stream=False, require_tools=False,
                      require_limit=False, require_profile=False, require_identity=True,
                      require_cache=False)
        calls = []

        def reply(url, headers, payload):
            calls.append(payload)
            raw = json.dumps(payload, ensure_ascii=False)
            text = "OpenAI"
            return 200, {}, json.dumps({"model": "gpt-5.2",
                                        "choices": [{"message": {"content": text},
                                                     "finish_reason": "stop"}]}).encode()

        result = inspect_resource("openai", "chat", CATALOG["openai"]["example"], "gpt-5.2",
                                  "test-only", policy, reply, probes=["identity"])
        names = [check["name"] for check in result["checks"]]
        self.assertEqual(names, ["身份询问"])
        self.assertEqual(result["success"], None)
        self.assertEqual(len(calls), 1)

    def test_transcript_capture_and_redaction(self):
        def reply(url, headers, payload):
            nonce = re.search(r"\b[a-f0-9]{12}\b", json.dumps(payload))[0]
            data = {"model": "gpt-4o", "choices": [{"message": {"content": nonce}, "finish_reason": "stop"}]}
            return 200, {"x-request-id": "req-1"}, json.dumps(data).encode()

        policy = dict(CATALOG["openai"]["policy"], require_stream=False, require_tools=False,
                      require_limit=False, require_profile=False, require_multiturn=False,
                      require_signature=False, require_params=False, require_cutoff=False,
                      require_identity=False)
        result = inspect_resource("openai", "chat", CATALOG["openai"]["example"], "gpt-4o",
                                  "top-secret-key", policy, reply)
        self.assertTrue(result["passed"], result)
        self.assertEqual(len(result["requests"]), policy["samples"] + policy["cache_samples"])
        self.assertTrue(any("提示缓存校验" in request["stage"] for request in result["requests"]))
        record = result["requests"][0]
        self.assertEqual(record["stage"], "基础请求 1/5")
        self.assertEqual(record["status"], 200)
        self.assertEqual(record["outcome"], "成功")
        self.assertIn("choices", record["response_body"])
        self.assertEqual(record["request_headers"]["Authorization"], "[已隐藏]")
        self.assertNotIn("top-secret-key", json.dumps(result, ensure_ascii=False))

    def test_claude_signature_check(self):
        def responder(with_signature):
            def reply(url, headers, payload):
                raw = json.dumps(payload)
                if "thinking" in payload:
                    content = [{"type": "thinking", "thinking": "calc", "signature":
                                "c2lnbmF0dXJlX2V4YW1wbGVfMTIzNDU2Nzg5MA=="},
                               {"type": "text", "text": "391"}] if with_signature else \
                              [{"type": "thinking", "thinking": "calc"}, {"type": "text", "text": "391"}]
                    stop = "end_turn"
                else:
                    nonce = re.search(r"\b[a-f0-9]{12}\b", raw)[0]
                    content = [{"type": "text", "text": nonce}]
                    stop = "end_turn"
                data = {"model": "claude-sonnet-4-20250514", "content": content, "stop_reason": stop}
                return 200, {}, json.dumps(data).encode()
            return reply

        policy = dict(CATALOG["ccmax"]["policy"], require_stream=False, require_tools=False,
                      require_limit=False, require_profile=False, require_multiturn=False,
                      require_params=False, require_cutoff=False, require_identity=False)
        okay = inspect_resource("ccmax", "anthropic", "https://gateway.example.org",
                                "claude-sonnet-4-20250514", "test-only", policy, responder(True))
        check = next(item for item in okay["checks"] if item["name"] == "Claude 签名标签")
        self.assertTrue(check["ok"], okay)
        missing = inspect_resource("ccmax", "anthropic", "https://gateway.example.org",
                                   "claude-sonnet-4-20250514", "test-only", policy, responder(False))
        check = next(item for item in missing["checks"] if item["name"] == "Claude 签名标签")
        self.assertFalse(check["ok"])
        self.assertFalse(missing["passed"])

    def test_claude_signature_adaptive_retry(self):
        def reply(url, headers, payload):
            raw = json.dumps(payload)
            if "thinking" in payload:
                if payload.get("thinking", {}).get("type") == "adaptive":
                    data = {"model": "claude-sonnet-5", "content": [
                        {"type": "thinking", "thinking": "calc", "signature": "c2lnbmF0dXJlX2FkYXB0aXZlMTIzNDU2Nzg5MA=="},
                        {"type": "text", "text": "391"}], "stop_reason": "end_turn"}
                    return 200, {}, json.dumps(data).encode()
                return 400, {}, b'{"error":{"message":"type=enabled not supported, use adaptive"}}'
            nonce = re.search(r"\b[a-f0-9]{12}\b", raw)[0]
            data = {"model": "claude-sonnet-5", "content": [{"type": "text", "text": nonce}],
                    "stop_reason": "end_turn"}
            return 200, {}, json.dumps(data).encode()

        policy = dict(CATALOG["ccmax"]["policy"], require_stream=False, require_tools=False,
                      require_limit=False, require_profile=False, require_multiturn=False,
                      require_params=False, require_cutoff=False, require_identity=False)
        result = inspect_resource("ccmax", "anthropic", "https://gateway.example.org",
                                  "claude-sonnet-5", "test-only", policy, reply)
        check = next(item for item in result["checks"] if item["name"] == "Claude 签名标签")
        self.assertTrue(check["ok"], result)
        self.assertIn("有效 signature", check["detail"])
        signature_requests = [request for request in result["requests"]
                              if request["stage"] == "Claude 签名标签校验"]
        self.assertEqual(len(signature_requests), 1)
        self.assertIn('"adaptive"', signature_requests[0]["request_body"])

    def test_unsupported_temperature_expectation(self):
        def responder(reject):
            def reply(url, headers, payload):
                raw = json.dumps(payload)
                if "temperature" in payload:
                    if reject:
                        return 400, {}, b'{"type":"error","error":{"message":"temperature not supported"}}'
                    data = {"model": "claude-sonnet-5", "content": [{"type": "text", "text": "OK"}],
                            "stop_reason": "end_turn"}
                    return 200, {}, json.dumps(data).encode()
                nonce = re.search(r"\b[a-f0-9]{12}\b", raw)[0]
                data = {"model": "claude-sonnet-5", "content": [{"type": "text", "text": nonce}],
                        "stop_reason": "end_turn"}
                return 200, {}, json.dumps(data).encode()
            return reply

        policy = dict(CATALOG["ccmax"]["policy"], require_stream=False, require_tools=False,
                      require_limit=False, require_profile=False, require_multiturn=False,
                      require_signature=False, require_cutoff=False, require_identity=False)
        rejected = inspect_resource("ccmax", "anthropic", "https://gateway.example.org",
                                    "claude-sonnet-5", "test-only", policy, responder(True))
        check = next(item for item in rejected["checks"] if item["name"] == "不支持参数校验")
        self.assertTrue(check["ok"], rejected)
        accepted = inspect_resource("ccmax", "anthropic", "https://gateway.example.org",
                                    "claude-sonnet-5", "test-only", policy, responder(False))
        check = next(item for item in accepted["checks"] if item["name"] == "不支持参数校验")
        self.assertTrue(check["ok"])
        self.assertTrue(check.get("warning"))

    def test_tools_auto_fallback_and_truncated_multiturn(self):
        def tool_reply(url, headers, payload):
            raw = json.dumps(payload)
            if "tools" in payload:
                if payload.get("tool_choice", {}).get("type") == "any":
                    return 400, {}, b'{"error":{"message":"tool_choice any not supported"}}'
                nonce = re.search(r"\b[a-f0-9]{12}\b", raw)[0]
                data = {"model": "claude-sonnet-4-20250514", "stop_reason": "tool_use", "content": [
                    {"type": "tool_use", "id": "toolu_1", "name": "confirm", "input": {"code": nonce}}]}
                return 200, {}, json.dumps(data).encode()
            nonce = re.search(r"\b[a-f0-9]{12}\b", raw)[0]
            data = {"model": "claude-sonnet-4-20250514", "stop_reason": "end_turn",
                    "content": [{"type": "text", "text": nonce}]}
            return 200, {}, json.dumps(data).encode()

        policy = dict(CATALOG["ccmax"]["policy"], require_stream=False, require_limit=False,
                      require_profile=False, require_multiturn=False, require_signature=False,
                      require_params=False, require_cutoff=False, require_identity=False)
        result = inspect_resource("ccmax", "anthropic", "https://gateway.example.org",
                                  "claude-sonnet-4-20250514", "test-only", policy, tool_reply)
        check = next(item for item in result["checks"] if item["name"] == "工具参数校验")
        self.assertTrue(check["ok"], result)
        self.assertTrue(check.get("warning"))
        self.assertIn("auto", check["detail"])

        def multi_reply(url, headers, payload):
            raw = json.dumps(payload, ensure_ascii=False)
            nonce = re.search(r"\b[a-f0-9]{12}\b", raw)
            if "tell me the access code" in raw:
                data = {"model": "gpt-4o", "choices": [{"message": {"content": ""}, "finish_reason": "length"}]}
            elif "what is 2+2?" in raw:
                data = {"model": "gpt-4o", "choices": [{"message": {"content": "4"}, "finish_reason": "stop"}]}
            elif "Remember this access code" in raw:
                data = {"model": "gpt-4o", "choices": [{"message": {"content": "OK"}, "finish_reason": "stop"}]}
            else:
                data = {"model": "gpt-4o", "choices": [{"message": {"content": nonce[0]}, "finish_reason": "stop"}]}
            return 200, {}, json.dumps(data).encode()

        policy = dict(CATALOG["openai"]["policy"], require_stream=False, require_tools=False,
                      require_limit=False, require_profile=False, require_signature=False,
                      require_params=False, require_cutoff=False, require_identity=False)
        result = inspect_resource("openai", "chat", CATALOG["openai"]["example"], "gpt-4o",
                                  "test-only", policy, multi_reply)
        check = next(item for item in result["checks"] if item["name"] == "多轮对话记忆")
        self.assertTrue(check["ok"], result)
        self.assertTrue(check.get("warning"))
        self.assertIn("截断", check["detail"])

    def test_model_swap_and_redaction(self):
        def wrong_model(url, headers, payload):
            nonce = re.search(r"\b[a-f0-9]{12}\b", json.dumps(payload))[0]
            return 200, {}, json.dumps({"model": "gpt-4.1-mini",
                                         "choices": [{"message": {"content": nonce}}]}).encode()

        result = self.inspect("openai", "chat", wrong_model)
        self.assertEqual(result["success"], 100)
        self.assertFalse(result["passed"])
        result = self.inspect("openai", "chat", lambda *args: (401, {}, b"test-only"))
        self.assertFalse(result["passed"])
        self.assertNotIn("test-only", json.dumps(result))
