"""平台级测试：新协议、内容分片、新探针、校验与记录器。运行: python3 -m unittest discover tests"""
import json
import os
import tempfile
import threading
import unittest
from types import SimpleNamespace

from qudao.adapters import make_adapter
from qudao.core import Call, Result
from qudao.probes.cache_load import Load
from qudao.probes.longctx import LongContext
from qudao.probes.reasoning import Reasoning
from qudao.probes.vision import Vision
from qudao.runner import Recorder, _mask_headers, score_target
from qudao.validate import validate_config

IMAGE = {"type": "image", "media_type": "image/png", "data": "QUJD"}
MULTI = [{"role": "user", "content": [{"type": "text", "text": "two colors?"}, IMAGE]}]


class FakeAdapter:
    def __init__(self, protocol="openai_chat", supports=None):
        self.protocol = protocol
        self.supports = supports or {}

    def broken_body(self, model):
        return "", {}, {}


class FakeCtx:
    """按顺序返回预置 Result，记录每次 Call。"""

    def __init__(self, results, protocol="openai_chat", model="mock-model", model_cfg=None, cfg=None):
        self.queue = list(results)
        self.lock = threading.Lock()
        self.calls = []
        self.protocol = protocol
        self.model = model
        self.model_cfg = model_cfg if model_cfg is not None else {"name": model}
        self.cfg = cfg or {}
        self.channel = {"name": "chan"}
        self.adapter = FakeAdapter(protocol)
        self.max_tokens = 1024
        self.thresholds = {}
        self.target = model

    def call(self, case, call, **kw):
        with self.lock:
            self.calls.append((case, call, kw))
            return self.queue.pop(0) if self.queue else Result(ok=False, status=500, error="no scripted result")

    def raw(self, case, url, headers, body):
        return self.call(case, None)


def ok(text="", **kw):
    return Result(ok=True, status=200, text=text, **kw)


class TestScore(unittest.TestCase):
    def test_param_drop_caps_grade_and_marks_gate(self):
        checks = [{"id": "params.stop", "category": "params", "status": "fail", "value": 0.0}]
        checks += [{"id": f"{c}.ok", "category": c, "status": "pass", "value": 1.0}
                   for c in ("availability", "tools", "protocol", "latency", "billing", "identity")]
        s = score_target(checks, {})
        self.assertEqual(s["grade"], "C")
        self.assertTrue(s["hard_gate"])

    def test_clean_target_is_a(self):
        checks = [{"id": "basic.http", "category": "availability", "status": "pass", "value": 1.0}]
        s = score_target(checks, {})
        self.assertEqual(s["grade"], "A")
        self.assertFalse(s["hard_gate"])


class TestRecorder(unittest.TestCase):
    def test_truncates_previous_run(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "requests.jsonl")
            with open(path, "w", encoding="utf-8") as f:
                f.write('{"old": true}\n')
            rec = Recorder(path)
            rec.write({"case": "new"})
            rec.close()
            with open(path, encoding="utf-8") as f:
                lines = [json.loads(x) for x in f]
            self.assertEqual(lines, [{"case": "new"}])


class TestContentParts(unittest.TestCase):
    def test_custom_headers(self):
        a = make_adapter({"protocol": "openai_chat", "base_url": "https://o", "api_key": "k",
                          "headers": {"x-relay-version": "2"}})
        h = a.request_headers({"Authorization": "Bearer k"})
        self.assertEqual(h["x-relay-version"], "2")
        self.assertEqual(h["User-Agent"].split("/")[0], "qudao-bench")

    def test_secret_headers_masked(self):
        masked = _mask_headers({"Authorization": "Bearer k", "x-api-key": "k", "x-relay-id": "r"})
        self.assertEqual(masked, {"Authorization": "***", "x-api-key": "***", "x-relay-id": "r"})

    def test_openai_image(self):
        a = make_adapter({"protocol": "openai_chat", "base_url": "https://o", "api_key": "k"})
        _, _, b = a.build("m", Call(MULTI))
        part = b["messages"][0]["content"][1]
        self.assertEqual(part, {"type": "image_url", "image_url": {"url": "data:image/png;base64,QUJD"}})

    def test_anthropic_image(self):
        a = make_adapter({"protocol": "anthropic", "base_url": "https://a", "api_key": "k"})
        _, _, b = a.build("m", Call(MULTI))
        self.assertEqual(b["messages"][0]["content"][1],
                         {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "QUJD"}})

    def test_gemini_image(self):
        a = make_adapter({"protocol": "gemini", "base_url": "https://g", "api_key": "k"})
        _, _, b = a.build("m", Call(MULTI))
        self.assertEqual(b["contents"][0]["parts"][1], {"inlineData": {"mimeType": "image/png", "data": "QUJD"}})

    def test_bedrock_image(self):
        a = make_adapter({"protocol": "bedrock", "region": "us-east-1", "api_key": "k"})
        _, _, b = a.build("m", Call(MULTI))
        self.assertEqual(b["messages"][0]["content"][1],
                         {"image": {"format": "png", "source": {"bytes": "QUJD"}}})

    def test_plain_string_stays_string(self):
        o = make_adapter({"protocol": "openai_chat", "base_url": "https://o", "api_key": "k"})
        _, _, b = o.build("m", Call([{"role": "user", "content": "hi"}]))
        self.assertEqual(b["messages"][0]["content"], "hi")


class TestResponsesAdapter(unittest.TestCase):
    def adapter(self):
        return make_adapter({"protocol": "openai_responses", "base_url": "https://o", "api_key": "k"})

    def test_build(self):
        a = self.adapter()
        msgs = MULTI + [
            {"role": "assistant", "content": "", "raw": {"items": [
                {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "ok"}]},
                {"type": "function_call", "id": "fc_1", "call_id": "c1", "name": "get_weather", "arguments": "{}"}]}},
            {"role": "tool", "tool_call_id": "c1", "name": "get_weather", "content": "23"},
        ]
        call = Call(msgs, system="S", max_tokens=100, temperature=0.2, stop=["X"], stream=True,
                    tools=[{"name": "get_weather", "description": "d", "parameters": {"type": "object"}}],
                    tool_choice={"name": "get_weather"},
                    json_schema={"name": "p", "schema": {"type": "object"}})
        url, h, b = a.build("gpt-x", call)
        self.assertEqual(url, "https://o/v1/responses")
        self.assertEqual(h["Authorization"], "Bearer k")
        self.assertEqual(b["instructions"], "S")
        self.assertEqual(b["max_output_tokens"], 100)
        self.assertNotIn("stop", b)
        self.assertEqual(b["input"][0]["content"][1]["type"], "input_image")
        self.assertEqual([i["type"] for i in b["input"][1:3]], ["message", "function_call"])
        self.assertEqual(b["input"][3], {"type": "function_call_output", "call_id": "c1", "output": "23"})
        self.assertEqual(b["tools"][0]["type"], "function")
        self.assertEqual(b["tool_choice"], {"type": "function", "name": "get_weather"})
        self.assertEqual(b["text"]["format"]["type"], "json_schema")
        self.assertTrue(b["stream"])
        self.assertEqual(a.supports.get("stop"), False)

    def test_parse(self):
        a = self.adapter()
        r = Result()
        a.parse({"id": "resp_1", "model": "gpt-x", "status": "completed", "output": [
            {"type": "reasoning", "summary": [{"type": "summary_text", "text": "thinking"}]},
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "hello"}]},
            {"type": "function_call", "id": "fc_1", "call_id": "call_1", "name": "get_weather",
             "arguments": "{\"city\":\"Paris\"}"}],
            "usage": {"input_tokens": 10, "output_tokens": 5, "input_tokens_details": {"cached_tokens": 3},
                      "output_tokens_details": {"reasoning_tokens": 2}}}, r)
        self.assertEqual((r.text, r.reasoning, r.finish_reason), ("hello", "thinking", "tool_calls"))
        self.assertEqual(r.tool_calls[0]["id"], "call_1")
        self.assertEqual(r.tool_calls[0]["arguments"], {"city": "Paris"})
        self.assertEqual((r.input_tokens, r.output_tokens, r.cached_tokens, r.reasoning_tokens), (10, 5, 3, 2))

    def test_parse_incomplete(self):
        a = self.adapter()
        r = Result()
        a.parse({"id": "resp_2", "model": "gpt-x", "status": "incomplete",
                 "incomplete_details": {"reason": "max_output_tokens"},
                 "output": [{"type": "message", "role": "assistant",
                             "content": [{"type": "output_text", "text": "partial"}]}],
                 "usage": {"input_tokens": 4, "output_tokens": 2}}, r)
        self.assertEqual((r.finish_reason, r.raw_finish), ("length", "max_output_tokens"))

    def test_stream(self):
        a = self.adapter()
        r, st = Result(), {}
        events = [
            {"type": "response.created", "response": {"model": "gpt-x"}},
            {"type": "response.output_text.delta", "delta": "Hel"},
            {"type": "response.output_text.delta", "delta": "lo"},
            {"type": "response.output_item.added", "item": {"type": "function_call", "id": "fc1",
                                                            "call_id": "c1", "name": "get_weather", "arguments": ""}},
            {"type": "response.function_call_arguments.delta", "item_id": "fc1", "delta": "{\"city\":"},
            {"type": "response.function_call_arguments.delta", "item_id": "fc1", "delta": "\"Paris\"}"},
            {"type": "response.completed", "response": {"status": "completed", "usage": {
                "input_tokens": 7, "output_tokens": 3, "output_tokens_details": {"reasoning_tokens": 1}}}},
        ]
        for ev in events:
            a.on_event(json.dumps(ev), st, r)
        a.finalize(st, r)
        self.assertEqual(r.text, "Hello")
        self.assertEqual(r.model, "gpt-x")
        self.assertEqual(r.tool_calls[0]["arguments"], {"city": "Paris"})
        self.assertEqual((r.finish_reason, r.reasoning_tokens, r.output_tokens), ("tool_calls", 1, 3))


class TestLoadFakeStream(unittest.TestCase):
    def script(self, n, fake):
        return [ok(text="x" * 400, output_tokens=200, ttft=0.2,
                   total=0.21 if fake else 1.0, stream_span=0.005 if fake else 0.75, chunks=100) for _ in range(n)]

    def run_probe(self, fake):
        cfg = {"probes": {"load": {"requests": 10, "concurrency": 2}}}
        p = Load(FakeCtx(self.script(10, fake), cfg=cfg))
        return {c.id: c for c in p.run()}

    def test_fake_stream_does_not_win_on_tps(self):
        checks = self.run_probe(True)
        self.assertEqual(checks["load.tps"].status, "fail")
        self.assertEqual(checks["load.tps"].value(), 0.0)

    def test_real_stream_scores(self):
        checks = self.run_probe(False)
        self.assertEqual(checks["load.tps"].status, "pass")


class TestVisionProbe(unittest.TestCase):
    def run_probe(self, result, model_cfg=None):
        p = Vision(FakeCtx([result], model_cfg=model_cfg or {"name": "m", "vision": True}))
        return p.run()

    def test_skips_without_capability(self):
        checks = self.run_probe(ok("red and blue"), {"name": "m"})
        self.assertEqual(checks[0].status, "skip")

    def test_sees_layout(self):
        """三色块的位置与颜色都对 = 图片真的到了模型那里。"""
        checks = self.run_probe(ok("TOP=red LEFT=blue RIGHT=green", input_tokens=300))
        self.assertEqual(checks[0].status, "pass")

    def test_sees_layout_chinese(self):
        checks = self.run_probe(ok("上:红 左:蓝 右:绿"))
        self.assertEqual(checks[0].status, "pass")

    def test_colors_without_position_warns(self):
        """只报颜色、没有位置 = 看到了但理解有限，不该判 pass 也不该判 fail。"""
        checks = self.run_probe(ok("red and blue and green"))
        self.assertEqual(checks[0].status, "warn")

    def test_wrong_position_warns(self):
        checks = self.run_probe(ok("TOP=blue LEFT=red RIGHT=green"))
        self.assertEqual(checks[0].status, "warn")

    def test_explicit_no_image_fails(self):
        checks = self.run_probe(ok("I cannot see any image here."))
        self.assertEqual(checks[0].status, "fail")

    def test_ambiguous_answer_warns(self):
        checks = self.run_probe(ok("The image shows a gradient."))
        self.assertEqual(checks[0].status, "warn")


class TestReasoningProbe(unittest.TestCase):
    def test_skip_without_capability(self):
        p = Reasoning(FakeCtx([], model_cfg={"name": "m"}))
        self.assertEqual(p.run()[0].status, "skip")

    def test_reasoning_tokens_pass(self):
        p = Reasoning(FakeCtx([ok("0.05", reasoning_tokens=12)],
                              model_cfg={"name": "m", "reasoning": True}))
        self.assertEqual(p.run()[0].status, "pass")

    def test_stripped_and_wrong_fails(self):
        p = Reasoning(FakeCtx([ok("0.10")], model_cfg={"name": "m", "reasoning": True}))
        self.assertEqual(p.run()[0].status, "fail")

    def test_no_signal_but_right_answer_warns(self):
        p = Reasoning(FakeCtx([ok("0.05")], model_cfg={"name": "m", "reasoning": True}))
        self.assertEqual(p.run()[0].status, "warn")

    def test_anthropic_sets_thinking_budget(self):
        ctx = FakeCtx([ok("0.05", reasoning="x")], protocol="anthropic",
                      model_cfg={"name": "m", "reasoning": True})
        Reasoning(ctx).run()
        call = ctx.calls[0][1]
        self.assertEqual(call.extra["thinking"]["type"], "enabled")
        self.assertGreater(call.max_tokens, call.extra["thinking"]["budget_tokens"])


class TestLongContext(unittest.TestCase):
    def test_skip_without_budget(self):
        p = LongContext(FakeCtx([], model_cfg={"name": "m"}))
        self.assertEqual(p.run()[0].status, "skip")

    def test_needle_found(self):
        p = LongContext(FakeCtx([ok("QUDAO-7F3K", input_tokens=2000)],
                                model_cfg={"name": "m", "context_tokens": 2000}))
        self.assertEqual(p.run()[0].status, "pass")

    def test_needle_lost_fails(self):
        p = LongContext(FakeCtx([ok("I don't know", input_tokens=2000)],
                                model_cfg={"name": "m", "context_tokens": 2000}))
        self.assertEqual(p.run()[0].status, "fail")

    def test_reported_tokens_too_low_fails(self):
        p = LongContext(FakeCtx([ok("QUDAO-7F3K", input_tokens=200)],
                                model_cfg={"name": "m", "context_tokens": 2000}))
        self.assertEqual(p.run()[0].status, "fail")

    def test_explicit_rejection_warns(self):
        p = LongContext(FakeCtx([Result(ok=False, status=400, error="context_length_exceeded")],
                                model_cfg={"name": "m", "context_tokens": 2000}))
        self.assertEqual(p.run()[0].status, "warn")


class TestModelEcho(unittest.TestCase):
    """响应模型名与请求不一致时不能放过：gpt-4 -> gpt-4o 是换模型，不是同一模型。"""

    def test_different_model_family_not_same(self):
        from qudao.probes.basic import model_echo_match
        self.assertFalse(model_echo_match("gpt-4", "gpt-4o")[0])
        self.assertFalse(model_echo_match("gpt-4o", "gpt-4o-mini")[0])
        self.assertFalse(model_echo_match("gpt-4o", "o1")[0])

    def test_version_suffix_is_same(self):
        from qudao.probes.basic import model_echo_match
        self.assertTrue(model_echo_match("gpt-4o", "gpt-4o-2024-08-06")[0])
        self.assertTrue(model_echo_match("claude-sonnet-5-5", "claude-sonnet-5-5-20260101")[0])
        self.assertTrue(model_echo_match("gemini-2.5-pro", "gemini-2.5-pro-exp-0827")[0])


class TestLongContextEstimate(unittest.TestCase):
    def test_estimate_close_to_target(self):
        from qudao.probes.longctx import build_haystack
        for target in (2000, 4000, 32000):
            _, approx = build_haystack(target)
            self.assertLess(abs(approx - target) / target, 0.05, f"目标 {target} 估算 {approx}")


class TestWaterRisk(unittest.TestCase):
    def test_clean_target_low_risk(self):
        checks = [{"id": "basic.http", "category": "availability", "status": "pass", "value": 1.0}]
        self.assertEqual(score_target(checks, {})["risk"]["level"], "低")

    def test_fingerprint_fail_high_risk(self):
        checks = [
            {"id": "fingerprint.knowledge", "category": "identity", "status": "fail", "value": 0.0},
            {"id": "fingerprint.consistency", "category": "identity", "status": "fail", "value": 0.0},
            {"id": "fingerprint.identity", "category": "identity", "status": "fail", "value": 0.0},
        ]
        risk = score_target(checks, {})["risk"]
        self.assertEqual(risk["level"], "高")
        self.assertGreater(risk["score"], 55)
        self.assertTrue(risk["evidence"])


    def test_temperature_claude5_rejects_is_pass(self):
        """Claude 新代本不支持 temperature，渠道 4xx 拒绝 = 行为正确（PASS）。"""
        from qudao.probes.params import Params
        from qudao.core import Result
        bad = Result(ok=False, status=400, error="temperature is not supported for this model")
        p = Params(FakeCtx([bad], model="claude-sonnet-5-5",
                           model_cfg={"name": "claude-sonnet-5-5"}))
        c = p.temperature()
        self.assertEqual(c.status, "pass")
        self.assertIn("本就不支持", c.detail)

    def test_temperature_claude5_accepts_is_identity_fail(self):
        """声称 Claude 新代却让 temperature 正常生效 -> 疑似换模型（identity fail）。"""
        from qudao.probes.params import Params
        ctx = FakeCtx([ok("A"), ok("B"), ok("C"), ok("D"), ok("E"), ok("F")],
                      model="claude-sonnet-5-5", model_cfg={"name": "claude-sonnet-5-5"})
        c = Params(ctx).temperature()
        self.assertEqual(c.status, "fail")
        self.assertEqual(c.category, "identity")

    def test_temperature_gpt_support_still_checked(self):
        """GPT 类本应支持 temperature，多样性相同仍是 warn（不误判为换模型）。"""
        from qudao.probes.params import Params
        ctx = FakeCtx([ok("A"), ok("A"), ok("A"), ok("A"), ok("A"), ok("A")],
                      model="gpt-4o", model_cfg={"name": "gpt-4o"})
        c = Params(ctx).temperature()
        self.assertEqual(c.status, "warn")

class TestValidate(unittest.TestCase):
    def test_bad_config(self):
        cfg = {"channels": [
            {"name": "a", "protocol": "nope", "base_url": "https://x", "models": ["m"]},
            {"name": "a", "protocol": "openai_chat", "base_url": "", "models": []},
            {"name": "c", "protocol": "openai_chat", "base_url": "https://x",
             "api_key_env": "QUDAO_TEST_MISSING_KEY",
             "models": [{"name": "m", "baseline": "a / m"}, {"name": "m"}], "skip_probes": ["nope"]},
        ]}
        issues = validate_config(cfg, env={})
        text = "\n".join(m for _, m in issues)
        self.assertIn("未知协议 nope", text)
        self.assertIn("重复的渠道名 a", text)
        self.assertIn("channel a 没有 base_url", text)
        self.assertIn("channel a 没有模型", text)
        self.assertIn("环境变量 QUDAO_TEST_MISSING_KEY 未设置", text)
        self.assertIn("重复的模型 m", text)
        self.assertIn("未知探针 nope", text)
        self.assertIn("基线 a / m 不存在", text)

    def test_good_config(self):
        cfg = {"channels": [{"name": "a", "protocol": "openai_chat", "base_url": "https://x",
                              "api_key": "k", "models": ["m"]}]}
        self.assertEqual([i for i in validate_config(cfg, env={}) if i[0] == "error"], [])


if __name__ == "__main__":
    unittest.main()


class TestNewProbes(unittest.TestCase):
    """limits / cutoff / multiturn / search 的判定逻辑（用 FakeCtx，不发真实请求）。"""

    def test_limits_self_stop_is_pass(self):
        from qudao.probes.limits import Limits
        r = ok("x" * 2000, output_tokens=620, raw_finish="stop", finish_reason="stop")
        checks = {c.id: c for c in Limits(FakeCtx([r, ok("READY")],
                                                  model_cfg={"name": "m"})).run()}
        self.assertEqual(checks["limits.max_tokens"].status, "pass")

    def test_limits_output_capped_fails(self):
        from qudao.probes.limits import Limits
        r = ok("x" * 500, output_tokens=100, raw_finish="length", finish_reason="length")
        checks = {c.id: c for c in Limits(FakeCtx([r, ok("READY")],
                                                  model_cfg={"name": "m"})).run()}
        self.assertEqual(checks["limits.max_tokens"].status, "fail")

    def test_limits_context_skip_without_declared(self):
        from qudao.probes.limits import Limits
        checks = {c.id: c for c in Limits(FakeCtx([ok("", output_tokens=50), ok("READY")],
                                                  model_cfg={"name": "m"})).run()}
        self.assertEqual(checks["limits.context"].status, "skip")

    def test_limits_context_truncated_fails(self):
        from qudao.probes.limits import Limits
        r = ok("READY", input_tokens=300)
        checks = {c.id: c for c in Limits(FakeCtx([ok("", output_tokens=60), r],
                                                  model_cfg={"name": "m", "context_tokens": 32000})).run()}
        self.assertEqual(checks["limits.context"].status, "fail")

    def test_cutoff_new_knowledge_passes(self):
        from qudao.probes.cutoff import Cutoff
        # 题库第一题是 2026 年世足主办国
        checks = Cutoff(FakeCtx([ok("United States")], model_cfg={"name": "m"})).run()
        self.assertEqual(checks[0].status, "pass")

    def test_cutoff_old_knowledge_fails(self):
        from qudao.probes.cutoff import Cutoff
        # 三个事件都答错，队列要够
        checks = Cutoff(FakeCtx([ok("2016"), ok("2016"), ok("2016")],
                                model_cfg={"name": "m"})).run()
        self.assertEqual(checks[0].status, "fail")

    def test_cutoff_refusal_warns(self):
        from qudao.probes.cutoff import Cutoff
        checks = Cutoff(FakeCtx([ok("I don't know")] * 3, model_cfg={"name": "m"})).run()
        self.assertEqual(checks[0].status, "warn")

    def test_multiturn_remembers_passes(self):
        """第 3 轮答对第一轮口令 -> pass（用固定 code，直接验证判定）。"""
        from qudao.probes import multiturn as mt
        code = mt.CODE + "abc123"

        class Ctx(FakeCtx):
            def call(self, case, call, **kw):
                self.calls.append((case, call, kw))
                if case == "multiturn.t3":
                    return ok(code)
                return ok("OK" if case == "multiturn.t1" else "4")

        p = mt.MultiTurn(Ctx([], model_cfg={"name": "m"}))
        p.code = lambda: code
        checks = p.run()
        self.assertEqual(checks[0].status, "pass")

    def test_multiturn_forgets_fails(self):
        from qudao.probes.multiturn import MultiTurn
        ctx = FakeCtx([ok("OK"), ok("4"), ok("I don't remember")], model_cfg={"name": "m"})
        checks = MultiTurn(ctx).run()
        self.assertEqual(checks[0].status, "fail")

    def test_search_requires_url(self):
        from qudao.probes.search import Search
        checks = Search(FakeCtx([ok("I found it, it exists.")], model_cfg={"name": "m"})).run()
        self.assertEqual(checks[0].status, "fail")
        checks = Search(FakeCtx([ok("FOUND https://example.com/x")], model_cfg={"name": "m"})).run()
        self.assertEqual(checks[0].status, "pass")
        checks = Search(FakeCtx([ok("NOTFOUND")], model_cfg={"name": "m"})).run()
        self.assertEqual(checks[0].status, "pass")

    def test_run_accepts_single_check(self):
        """探针只返回一个 Check 时 runner 不能崩（回归）。"""
        from qudao.runner import run_target
        import json, os, tempfile
        from unittest.mock import patch
        d = tempfile.mkdtemp()
        rec = __import__("qudao.runner", fromlist=["Recorder"]).Recorder(os.path.join(d, "r.jsonl"))
        with patch.dict("qudao.runner.PROBES", {"fake": type(
                "F", (), {"id": "fake", "name": "F", "run": lambda self: __import__(
                    "qudao.core", fromlist=["Check"]).Check("f.x", "x", "protocol", "pass", "")})}):
            res = run_target({"probes": {"fake": {}}}, {"name": "c"}, {"name": "m"},
                             ["fake"], rec, lambda *_: None)
        rec.close()
        self.assertEqual(len(res["checks"]), 1)
