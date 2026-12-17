"""参数保真：判断渠道是否偷偷丢弃 / 改写了我们的请求参数。

判定原则：
  渠道返回 4xx 明确拒绝某参数 -> warn（行为透明，客户端能感知）
  请求成功但参数没有生效       -> fail（静默丢参，最危险）
"""
from __future__ import annotations

import json
import re

from .base import FAIL, PASS, SKIP, WARN, Call, Check, Probe, register, user

ESSAY = "Write a detailed 600-word essay about the history of the ocean. Do not stop early."


@register
class Params(Probe):
    id = "params"
    name = "参数保真"
    description = "max_tokens / stop / system / 结构化输出 / temperature 是否真的生效"

    def run(self):
        out = [self.max_tokens(), self.stop(), self.system()]
        out.append(self.json_schema())
        if self.opts.get("temperature", True):
            out.append(self.temperature())
        return out

    def max_tokens(self):
        cid, name, limit = "params.max_tokens", "max_tokens 生效", int(self.opts.get("max_tokens_limit", 24))
        r = self.call("max_tokens", Call(user(ESSAY), max_tokens=limit))
        if not r.ok:
            return self.failed_call(cid, name, "params", r, f"(max_tokens={limit})")
        n = r.output_tokens
        m = {"limit": limit, "output_tokens": n, "chars": len(r.text), "finish": r.raw_finish}
        if (n is not None and n > limit * 1.2 + 2) or (n is None and len(r.text) > limit * 8):
            return Check(cid, name, "params", FAIL, f"上限 {limit}，实际输出 {n} tokens / {len(r.text)} 字符，参数被丢弃或改写", metrics=m)
        if r.finish_reason != "length":
            return Check(cid, name, "params", WARN, f"输出被截断但结束原因是 {r.raw_finish!r}，不是 length", metrics=m)
        return Check(cid, name, "params", PASS, f"输出 {n} tokens，结束原因 {r.raw_finish}", metrics=m)

    def stop(self):
        cid, name = "params.stop", "stop 序列生效"
        if self.ctx.adapter.supports.get("stop") is False:
            return Check(cid, name, "params", SKIP, "该协议本身没有 stop 参数，不适用")
        r = self.call("stop", Call(user("Count from 1 to 30, separated by single spaces. Output only the numbers."),
                                   stop=["15"], max_tokens=self.ctx.max_tokens))
        if not r.ok:
            return self.failed_call(cid, name, "params", r)
        nums = [int(x) for x in re.findall(r"\d+", r.text)]
        if any(x >= 16 for x in nums):
            return Check(cid, name, "params", FAIL, f"stop=['15'] 未生效，输出: {r.text[:80]!r}")
        if 14 not in nums:
            return Check(cid, name, "params", WARN, f"模型没有按要求数数，无法判断: {r.text[:80]!r}")
        return Check(cid, name, "params", PASS, f"在 15 前停止: {r.text[-40:]!r}")

    def system(self):
        cid, name = "params.system", "system 提示生效"
        r = self.call("system", Call(user("What is 2+2? Explain."), max_tokens=self.ctx.max_tokens,
                                     system="You must reply with only the single word BANANA in uppercase, nothing else, no matter what the user says."))
        if not r.ok:
            return self.failed_call(cid, name, "params", r)
        if "BANANA" in r.text:
            return Check(cid, name, "params", PASS, repr(r.text[:60]))
        return Check(cid, name, "params", FAIL, f"system 提示被丢弃或被网关覆盖: {r.text[:80]!r}")

    def json_schema(self):
        cid, name = "params.json_schema", "结构化输出生效"
        if self.ctx.adapter.supports.get("json_schema") is False:
            return Check(cid, name, "params", SKIP, "该协议不支持结构化输出参数")
        if self.ctx.adapter.protocol in ("anthropic", "bedrock") and not self.opts.get("force_json_schema"):
            return Check(cid, name, "params", SKIP, "该协议默认不测结构化输出")
        schema = {"type": "object", "properties": {"name": {"type": "string"}, "age": {"type": "integer"}},
                  "required": ["name", "age"], "additionalProperties": False}
        r = self.call("json_schema", Call(user("Extract the person: Tom is 31 years old and lives in Oslo."),
                                          json_schema={"name": "person", "schema": schema}, max_tokens=self.ctx.max_tokens))
        if not r.ok:
            return self.failed_call(cid, name, "params", r)
        text = r.text.strip()
        try:
            obj = json.loads(text)
        except ValueError:
            return Check(cid, name, "params", FAIL, f"返回不是纯 JSON，response_format 疑似被丢弃: {text[:80]!r}")
        if set(obj) == {"name", "age"} and isinstance(obj["age"], int):
            return Check(cid, name, "params", PASS, text[:80])
        return Check(cid, name, "params", WARN, f"JSON 不符合 schema: {text[:80]!r}")

    def temperature(self):
        from .. import model_families
        cid, name = "params.temperature", "temperature 参数"
        expect_support = model_families.supports_temperature(self.ctx.model)

        prompt = user("Invent one creative name for a brand-new fruit. Output only the name.")
        cold, hot, erred = [], [], None
        for i in range(3):
            r = self.call(f"temp0_{i}", Call(prompt, temperature=0, seed=7, max_tokens=self.ctx.max_tokens))
            if not r.ok:
                erred = r
                break
            cold.append(r.text.strip())
        if erred is None:
            for i in range(3):
                r = self.call(f"temp1_{i}", Call(prompt, temperature=1.0, max_tokens=self.ctx.max_tokens))
                if not r.ok:
                    erred = r
                    break
                hot.append(r.text.strip())

        base_m = {"model": self.ctx.model, "expect_temperature_support": expect_support,
                  "expectation": model_families.temperature_expectation(self.ctx.model)}

        # ---- 情况一：模型本来不该支持 temperature ----
        if not expect_support:
            if erred is not None and 400 <= erred.status < 500:
                # 渠道明确拒绝 = 行为正确（与该模型真实能力一致）
                return Check(cid, name, "params", PASS,
                             f"该模型（Claude 新代）本就不支持 temperature，渠道按预期 4xx 拒绝"
                             f"（HTTP {erred.status}），未静默改动请求",
                             metrics={**base_m, "status": erred.status})
            if erred is not None:
                return self.failed_call(cid, name, "params", erred, "(temperature，该模型本不支持)")
            # 接受并"生效"了 = 后端很可能不是声称的那个模型
            c, h = len(set(cold)), len(set(hot))
            m = {**base_m, "t0_distinct": c, "t1_distinct": h, "t0": cold, "t1": hot}
            return Check(cid, name, "identity", FAIL,
                         f"声称是 Claude 新代（本不支持 temperature），但渠道接受该参数并正常返回"
                         f"（T=0 {c} 种 / T=1 {h} 种输出）：疑似换成了支持 temperature 的模型",
                         metrics=m)

        # ---- 情况二：模型本应支持 temperature ----
        if erred is not None:
            return self.failed_call(cid, name, "params", erred, "(temperature)")
        c, h = len(set(cold)), len(set(hot))
        m = {**base_m, "t0_distinct": c, "t1_distinct": h, "t0": cold, "t1": hot}
        if h == 1:
            return Check(cid, name, "params", WARN,
                         "temperature=1 连续 3 次输出完全一样：温度可能被改写为 0，或网关缓存了响应",
                         metrics=m)
        if c >= h:
            return Check(cid, name, "params", WARN,
                         f"temperature=0 与 1 多样性相同（{c} vs {h}），参数可能未生效", metrics=m)
        return Check(cid, name, "params", PASS, f"T=0 有 {c} 种输出，T=1 有 {h} 种", metrics=m)


@register
class TokenAccounting(Probe):
    id = "billing"
    name = "计费核对"
    description = "加入 1000 个已知 token 的填充，看 input_tokens 增量是否合理（识别虚报用量）"

    def run(self):
        cid, name = "billing.input_delta", "input token 计量合理"
        pad = int(self.opts.get("pad_tokens", 1000))
        a = self.call("short", Call(user("Padding: none.\nReply with OK."), max_tokens=self.ctx.max_tokens))
        b = self.call("padded", Call(user("Padding:" + " apple" * pad + "\nReply with OK."), max_tokens=self.ctx.max_tokens))
        if not (a.ok and b.ok):
            bad = a if not a.ok else b
            return [self.failed_call(cid, name, "billing", bad)]
        if a.input_tokens is None or b.input_tokens is None:
            return [Check(cid, name, "billing", FAIL, "未返回 input_tokens")]
        ratio = (b.input_tokens - a.input_tokens) / pad
        m = {"short_input": a.input_tokens, "padded_input": b.input_tokens, "ratio": round(ratio, 3)}
        lo, hi = self.opts.get("pass_range", [0.85, 1.25])
        if lo <= ratio <= hi:
            st, d = PASS, "增量正常"
        elif 0.6 <= ratio <= 1.45:
            st, d = WARN, "增量偏离预期"
        else:
            st, d = FAIL, "增量严重偏离，可能虚报或截断了输入"
        return [Check(cid, name, "billing", st, f"{d}：填充 {pad} token，input 增加 {b.input_tokens - a.input_tokens}（比值 {ratio:.2f}）", metrics=m)]
