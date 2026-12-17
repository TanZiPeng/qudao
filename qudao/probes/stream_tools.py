"""流式（真假流式识别）与工具调用。"""
from __future__ import annotations

import json

from .base import FAIL, PASS, SKIP, WARN, Call, Check, Probe, register, user

WEATHER = {"name": "get_weather", "description": "Get the current weather for a city.",
           "parameters": {"type": "object", "properties": {
               "city": {"type": "string", "description": "City name"},
               "unit": {"type": "string", "enum": ["celsius", "fahrenheit"]}}, "required": ["city"]}}
CLOCK = {"name": "get_time", "description": "Get the current time in a timezone.",
         "parameters": {"type": "object", "properties": {"timezone": {"type": "string"}}, "required": ["timezone"]}}


@register
class Stream(Probe):
    id = "stream"
    name = "流式"
    description = "流式是否可用、是否假流式（上游非流式后一次性拆块吐出）、是否带 usage"

    def run(self):
        r = self.call("essay", Call(user("Write about 250 words on the history of tea."), stream=True,
                                    max_tokens=max(self.ctx.max_tokens, 1024)))
        if not r.ok:
            return [Check("stream.ok", "流式可用", "protocol", FAIL, r.error[:300])]
        out = r.output_tokens or len(r.text) // 4
        gen = max(r.total - (r.ttft or 0), 1e-6)
        m = {"ttft": r.ttft, "total": round(r.total, 3), "chunks": r.chunks,
             "span": None if r.stream_span is None else round(r.stream_span, 3),
             "output_tokens": r.output_tokens, "tps": round(out / gen, 1)}
        checks = [Check("stream.ok", "流式可用", "protocol", PASS,
                        f"TTFT {r.ttft or 0:.2f}s，{r.chunks} 块", metrics=m)]
        min_span = float(self.opts.get("fake_span_s", 0.3))
        if r.chunks <= 2:
            checks.append(Check("stream.real", "真流式", "protocol", FAIL, f"只有 {r.chunks} 个分块，假流式", metrics=m))
        elif out >= 80 and (r.stream_span or 0) < min_span:
            checks.append(Check("stream.real", "真流式", "protocol", FAIL,
                                f"{out} tokens 在 {r.stream_span:.3f}s 内全部到达，疑似上游非流式后拆块", metrics=m))
        else:
            checks.append(Check("stream.real", "真流式", "protocol", PASS,
                                f"内容跨度 {r.stream_span or 0:.2f}s，约 {m['tps']} tok/s", metrics=m))
        checks.append(Check("stream.usage", "流式返回 usage", "billing",
                            PASS if r.output_tokens is not None else WARN,
                            "有" if r.output_tokens is not None else "流式结束时没有 usage，无法核对流式计费"))
        checks.append(Check("stream.finish", "流式返回结束原因", "protocol",
                            PASS if r.raw_finish else WARN, r.raw_finish or "缺少 finish_reason"))
        return checks


@register
class Tools(Probe):
    id = "tools"
    name = "工具调用"
    description = "自动调用、强制指定、并行调用、结果回传、流式工具调用"

    def run(self):
        checks, first = self.auto()
        checks.append(self.forced())
        checks.append(self.parallel())
        checks.append(self.roundtrip(first))
        checks.append(self.streamed())
        return checks

    def _weather_ok(self, r):
        for t in r.tool_calls:
            if t["name"] == "get_weather" and isinstance(t["arguments"], dict) and "paris" in str(t["arguments"].get("city", "")).lower():
                return True
        return False

    def auto(self):
        cid, name = "tools.auto", "自动触发工具"
        r = self.call("auto", Call(user("What's the weather in Paris right now? Use celsius."),
                                   tools=[WEATHER, CLOCK], max_tokens=self.ctx.max_tokens))
        if not r.ok:
            return [self.failed_call(cid, name, "tools", r)], None
        checks = []
        if not r.tool_calls:
            checks.append(Check(cid, name, "tools", FAIL, f"没有触发工具，工具定义可能被丢弃: {r.text[:80]!r}"))
            return checks, None
        bad = [t for t in r.tool_calls if t["arguments"] is None]
        if bad:
            checks.append(Check(cid, name, "tools", FAIL, f"工具参数不是合法 JSON: {bad[0]['arguments_raw'][:80]!r}"))
            return checks, None
        ok = self._weather_ok(r)
        checks.append(Check(cid, name, "tools", PASS if ok else WARN,
                            json.dumps([{t['name']: t['arguments']} for t in r.tool_calls], ensure_ascii=False)[:160]))
        checks.append(Check("tools.finish", "工具结束原因正确", "tools",
                            PASS if r.finish_reason == "tool_calls" else WARN, f"finish={r.raw_finish!r}"))
        return checks, (r if ok else None)

    def forced(self):
        cid, name = "tools.forced", "tool_choice 强制指定"
        r = self.call("forced", Call(user("Tell me a short joke."), tools=[WEATHER, CLOCK],
                                     tool_choice={"name": "get_time"}, max_tokens=self.ctx.max_tokens))
        if not r.ok:
            return self.failed_call(cid, name, "tools", r)
        names = [t["name"] for t in r.tool_calls]
        if names and set(names) == {"get_time"}:
            return Check(cid, name, "tools", PASS, f"调用了 {names}")
        return Check(cid, name, "tools", FAIL, f"指定 get_time，实际 {names or '未调用'}，tool_choice 疑似被丢弃")

    def parallel(self):
        cid, name = "tools.parallel", "并行工具调用"
        r = self.call("parallel", Call(user("Get the current weather in Paris and in Tokyo. Call the tool for both cities at once."),
                                       tools=[WEATHER], max_tokens=self.ctx.max_tokens))
        if not r.ok:
            return self.failed_call(cid, name, "tools", r)
        n = sum(1 for t in r.tool_calls if t["name"] == "get_weather")
        if n >= 2:
            return Check(cid, name, "tools", PASS, f"一次返回 {n} 个调用")
        return Check(cid, name, "tools", WARN if n == 1 else FAIL, f"只返回 {n} 个调用")

    def roundtrip(self, first):
        cid, name = "tools.roundtrip", "工具结果回传"
        if first is None:
            return Check(cid, name, "tools", SKIP, "自动调用未通过，跳过")
        msgs = user("What's the weather in Paris right now? Use celsius.") + [first.assistant_message()]
        for t in first.tool_calls:
            msgs.append({"role": "tool", "tool_call_id": t["id"], "name": t["name"],
                         "content": json.dumps({"temperature_c": 23, "condition": "sunny"})})
        r = self.call("roundtrip", Call(msgs, tools=[WEATHER, CLOCK], max_tokens=self.ctx.max_tokens))
        if not r.ok:
            return self.failed_call(cid, name, "tools", r)
        if "23" in r.text:
            return Check(cid, name, "tools", PASS, r.text[:100])
        return Check(cid, name, "tools", FAIL, f"回答没用上工具结果 23°C: {r.text[:100]!r}")

    def streamed(self):
        cid, name = "tools.stream", "流式工具调用"
        r = self.call("stream", Call(user("What's the weather in Paris right now? Use celsius."),
                                     tools=[WEATHER, CLOCK], stream=True, max_tokens=self.ctx.max_tokens))
        if not r.ok:
            return self.failed_call(cid, name, "tools", r)
        if self._weather_ok(r):
            return Check(cid, name, "tools", PASS, f"{r.chunks} 块拼出完整参数")
        if r.tool_calls:
            return Check(cid, name, "tools", FAIL, f"流式拼接后参数异常: {r.tool_calls[0]['arguments_raw'][:80]!r}")
        return Check(cid, name, "tools", FAIL, "流式下没有返回工具调用")
