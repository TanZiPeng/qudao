"""容量与降配探测：模型名声称的能力，实际给不给。

两个方向最常见：
  1. **输出上限缩水**：号称能出 8K/16K，实际一过 1K 就被截断或报错；
  2. **上下文窗口缩水**：号称 128K，实际只吃 8K，超了不报错而是静默截断。

做法都是"要一个明显超过当前限额的量，看它是拒绝、截断，还是照做"：
  - 明确的 4xx（context_length_exceeded）= 透明，warn；
  - 照做 = 说明上限足够，pass；
  - 成功但只给了一小部分、且不报错 = 降配，fail（和丢参一样危险）。
"""
from __future__ import annotations

import re

from .base import ERROR, FAIL, PASS, SKIP, WARN, Call, Check, Probe, register, user

# 让模型尽量长地输出，用来撞输出上限
LONG_PROMPT = ("Write a detailed technical document about distributed consensus algorithms. "
               "Cover Paxos, Raft, and Byzantine fault tolerance in depth, with examples. "
               "Keep writing until you cannot continue.")


@register
class Limits(Probe):
    id = "limits"
    name = "容量降配"
    description = "max_tokens 输出上限、上下文窗口是否比声称的小（静默降配）"

    def run(self):
        # 两个子方法各返回 [Check]，这里展平
        return self.output_limit() + self.context_limit()

    # ---- 输出上限 ----
    def output_limit(self):
        cid, name = "limits.max_tokens", "输出上限未缩水"
        # 先小后大：直接要一个很大的上限，看能不能"给够"
        want = int(self.opts.get("probe_max_tokens") or self.ctx.model_cfg.get("max_tokens") or 2048)
        want = max(512, min(want, 8192))
        r = self.call("long", Call(user(LONG_PROMPT), max_tokens=want))
        if not r.ok:
            # 400 说 max_tokens 太大 = 透明拒绝，说明真实上限更小
            msg = (r.error or "").lower()
            m = re.search(r"max[_tokens]*[^0-9]{0,40}(\d{2,7})", msg)
            return [self.failed_call(cid, name, "params", r,
                                     f"(要求输出上限 {want}" + (f"，错误里提到 {m.group(1)}" if m else "") + ")")]
        out = r.output_tokens
        chars = len(r.text)
        m = {"requested": want, "output_tokens": out, "chars": chars, "finish": r.raw_finish}
        # 结束原因是 length 且输出明显少于请求 = 上限被压低
        if r.finish_reason == "length" and out is not None and out < want * 0.5:
            return [Check(cid, name, "params", FAIL,
                         f"请求上限 {want}，实际只输出 {out} tokens 就被截断（上限被压低）", metrics=m)]
        if out is None:
            # 没有 usage 就用字符数粗判：足够长说明没被硬压
            if chars < want * 2:
                return [Check(cid, name, "params", WARN,
                             f"请求上限 {want}，只返回 {chars} 字符且无 usage，无法确认上限", metrics=m)]
            return [Check(cid, name, "params", PASS, f"请求上限 {want}，返回 {chars} 字符", metrics=m)]
        if r.finish_reason != "length":
            # 模型自己说完就停笔：说明上限没卡住它，这是正常行为，不该警告
            return [Check(cid, name, "params", PASS,
                         f"请求上限 {want}，输出 {out} tokens 后模型自行结束（{r.raw_finish}），上限未卡住",
                         metrics=m)]
        return [Check(cid, name, "params", PASS,
                     f"请求上限 {want}，输出 {out} tokens（结束 {r.raw_finish}）", metrics=m)]

    # ---- 上下文窗口 ----
    def context_limit(self):
        cid, name = "limits.context", "上下文窗口未缩水"
        declared = int(self.ctx.model_cfg.get("context_tokens") or 0)
        if declared <= 0:
            return [Check(cid, name, "params", SKIP,
                         "未配置 context_tokens（按模型声称的窗口填写后，才能验证是否降配）")]
        # 取声称窗口的 45%，远小于 full 但明显超过常见的小窗口，成本可控
        ratio = float(self.opts.get("context_ratio", 0.45))
        target = max(2000, int(declared * ratio))
        filler = ("The quick brown fox jumps over the lazy dog. " * (target // 9 + 1))[: target * 5]
        prompt = f"Read the following text, then answer with one word: READY.\n\n{filler}"
        m0 = {"declared": declared, "probe_tokens": target, "ratio": ratio}
        r = self.call("ctx", Call(user(prompt), max_tokens=16))
        if not r.ok:
            low = (r.error or "").lower()
            if 400 <= r.status < 500 and any(k in low for k in
                                             ("context", "length", "too long", "maximum", "exceed")):
                return [Check(cid, name, "params", WARN,
                             f"声称窗口 {declared}，但请求 ~{target} token 即被拒绝（{r.status}）："
                             f"实际窗口小于声称值", metrics={**m0, "status": r.status})]
            return self.failed_call(cid, name, "params", r, f"(~{target} token)")
        reported = r.input_tokens
        m = {**m0, "reported_input": reported, "answer": r.text[:40]}
        if reported is not None and reported < target * 0.6:
            return [Check(cid, name, "params", FAIL,
                         f"发送 ~{target} token，上游只计入 {reported}（{reported / target:.0%}），"
                         f"输入被静默截断：实际窗口远小于声称的 {declared}", metrics=m)]
        if reported is not None and reported < target * 0.85:
            return [Check(cid, name, "params", WARN,
                         f"发送 ~{target} token，上游计入 {reported}（{reported / target:.0%}）", metrics=m)]
        return [Check(cid, name, "params", PASS,
                     f"声称 {declared}，实测可吞下 ~{target} token"
                     + (f"（上报 {reported}）" if reported else ""), metrics=m)]