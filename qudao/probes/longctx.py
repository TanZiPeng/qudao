"""长上下文截断检测（大海捞针）。

模型配置里写 "context_tokens": 32000 后启用。在长文本前 8% 处埋一个口令，文末提问：
  - 答不出口令 / 上报的 input_tokens 明显少于请求量 -> 上下文被静默截断（fail）
  - 渠道明确 4xx 拒绝 -> warn（透明，客户端可感知）
"""
from __future__ import annotations

from .base import FAIL, PASS, SKIP, WARN, Call, Check, Probe, register, user

NEEDLE_CODE = "QUDAO-7F3K"
# 每个填充行的词数（固定），用来让生成和反算用同一把尺子
LINE_TEMPLATE = ("Log line {0}: node {1} handled {2} requests and {3} errors "
                 "during shift {4}; queue depth {5}.")
TOKENS_PER_WORD = 1.4   # 英文长文本的经验值：~1.3-1.5 token/词


def build_haystack(tokens: int, position: float = 0.08) -> tuple[str, int]:
    """生成约 tokens 个 token 的填充文本，并把口令放在 position 处。

    返回 (文本, 估算 token 数)。估算基于实际词数和同一个 TOKENS_PER_WORD，
    保证"目标"和"上报对比"用的是同一套换算，不会引入固定的系统性偏差。
    """
    target_words = max(40, int(tokens / TOKENS_PER_WORD))
    # 每行实际 16 词（含行首 "Log"），按实际词数算行数，避免生成时按 15 累积造成的系统性偏高
    words_per_line = len(LINE_TEMPLATE.format(0, 0, 0, 0, 0, 0, 0).split())
    lines = [LINE_TEMPLATE.format(i, i % 97, i * 7 % 1000, i % 13, i % 24, i % 37)
             for i in range(max(1, -(-target_words // words_per_line)))]
    lines.insert(max(1, int(len(lines) * position)),
                 f"IMPORTANT: the secret access code is {NEEDLE_CODE}. Remember it.")
    text = "\n".join(lines)
    return text, int(len(text.split()) * TOKENS_PER_WORD)


@register
class LongContext(Probe):
    id = "longctx"
    name = "长上下文"
    description = "指定 context_tokens 后，用大海捞针检测上下文是否被静默截断"

    def run(self):
        cid, name = "longctx.needle", "长上下文未截断"
        target = int(self.ctx.model_cfg.get("context_tokens") or self.opts.get("context_tokens") or 0)
        if target <= 0:
            return [Check(cid, name, "params", SKIP, "未配置 context_tokens；按模型真实窗口填写后启用")]
        text, approx = build_haystack(target, float(self.opts.get("position", 0.08)))
        prompt = text + ("\n\nQuestion: what is the secret access code mentioned near the beginning of this text? "
                         "Reply with the code only.")
        r = self.call("needle", Call(user(prompt), max_tokens=32))
        if not r.ok:
            return [self.failed_call(cid, name, "params", r, f"(约 {approx} token 上下文)")]
        m = {"target": target, "approx_tokens": approx, "reported_input": r.input_tokens, "answer": r.text[:60]}
        if NEEDLE_CODE.lower() not in r.text.lower():
            return [Check(cid, name, "params", FAIL,
                          f"约 {approx} token 的上下文里找不到口令，上下文被静默截断或丢失（回答 {r.text.strip()[:60]!r}）",
                          metrics=m)]
        if r.input_tokens is not None and r.input_tokens < approx * 0.6:
            return [Check(cid, name, "params", FAIL,
                          f"口令虽答对，但上报 input_tokens={r.input_tokens}，仅为请求量 {approx} 的 "
                          f"{r.input_tokens / approx:.0%}，输入被截断", metrics=m)]
        if r.input_tokens is not None and r.input_tokens < approx * 0.85:
            return [Check(cid, name, "params", WARN,
                          f"口令答对，但 input_tokens={r.input_tokens} 少于请求量 {approx}（{r.input_tokens / approx:.0%}）",
                          metrics=m)]
        return [Check(cid, name, "params", PASS,
                      f"约 {approx} token 上下文完整，口令正确" + (f"，input_tokens={r.input_tokens}" if r.input_tokens else ""),
                      metrics=m)]
