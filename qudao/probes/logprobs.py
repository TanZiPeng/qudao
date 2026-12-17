"""跨模型 token 概率分布比对（换模型的最强证据之一）。

同一提示交给不同模型，输出的 token 分布（logprobs）会有差异。如果渠道声称是 A 模型、
却和 A 官方基线的分布差得离谱，而更接近某个小模型，那就基本可以断定换了模型。

注意：
  - 需要渠道支持 logprobs（OpenAI Chat 系）；不支持则 skip，不冤枉渠道；
  - 需要**基线**结果才能比对。没有基线时只采集分布特征，用于事后人工/脚本比对；
  - 这是统计证据，不是密码学证明，报告里按"相似度 + 置信度"表述。
"""
from __future__ import annotations

import math

from .base import FAIL, PASS, SKIP, WARN, Call, Check, Probe, register, user

PROMPT = "Write one short sentence about the ocean."
# 用于比对的稳定特征
FINGER_PROMPT = "What is the capital of France? Answer with the city name only."


def _entropy(logprobs: list) -> float | None:
    """平均每个 token 的分布熵：模型越"犹豫"，熵越高。"""
    vals = [lp.get("logprob") for lp in logprobs if lp.get("logprob") is not None]
    if not vals:
        return None
    # logprob 是 log 概率；换回概率再算平均
    return round(-sum(vals) / len(vals), 4)


def _top1_agree(a: list, b: list) -> float | None:
    """两条分布的 top-1 token 一致率。"""
    if not a or not b:
        return None
    n = min(len(a), len(b))
    same = sum(1 for i in range(n) if a[i].get("token") == b[i].get("token"))
    return round(same / n, 3)


@register
class Logprobs(Probe):
    id = "logprobs"
    name = "概率分布"
    description = "token 级 logprobs 分布特征，与基线比对识别换模型（需渠道支持 logprobs）"

    def run(self):
        cid, name = "logprobs.fingerprint", "概率分布可用"
        if not self.ctx.adapter.supports.get("logprobs", True):
            return [Check(cid, name, "identity", SKIP, "该协议不支持 logprobs")]
        r = self.call("sample", Call(user(FINGER_PROMPT), temperature=0, max_tokens=16, logprobs=True))
        if not r.ok:
            return [self.failed_call(cid, name, "identity", r, "(logprobs)")]
        if not r.logprobs:
            return [Check(cid, name, "identity", WARN,
                          "渠道没有返回 logprobs（可能在网关层被丢弃），无法做分布比对")]
        ent = _entropy(r.logprobs)
        m = {"tokens": len(r.logprobs), "entropy": ent, "answer": r.text[:80],
             "top": [{"t": lp.get("token"), "p": lp.get("logprob")} for lp in r.logprobs[:8]]}
        return [Check(cid, name, "identity", PASS,
                      f"拿到 {len(r.logprobs)} 个 token 的概率，平均熵 {ent}", metrics=m)]

    def compare(self, mine: list, base: list, base_name: str):
        """与基线分布比对；供报告层调用。"""
        agree = _top1_agree(mine, base)
        if agree is None:
            return [Check("logprobs.similarity", "与基线分布相似", "identity", SKIP, "基线分布缺失")]
        status = PASS if agree >= 0.8 else WARN if agree >= 0.5 else FAIL
        return [Check("logprobs.similarity", "与基线分布相似", "identity", status,
                     f"与 {base_name} 的 top-1 token 一致率 {agree:.0%}", metrics={"agree": agree})]