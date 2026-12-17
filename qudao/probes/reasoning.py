"""思考/推理参数透传。

模型配置里写 "reasoning": true 后启用。按协议自动带上思考参数，然后看：
  - 响应里有思考内容（Anthropic thinking / Gemini thought / reasoning_content）
  - 或 usage 里有 reasoning_tokens
两者都没有时，思考参数很可能被网关丢弃。
"""
from __future__ import annotations

from .base import FAIL, PASS, SKIP, WARN, Call, Check, Probe, register, user

QUESTION = ("A bat and a ball cost $1.10 in total. The bat costs $1.00 more than the ball. "
            "How much does the ball cost? Answer with the price only.")
CORRECT = ("0.05", "5 cents", "five cents", "5美分", "5 美分", "$.05")


@register
class Reasoning(Probe):
    id = "reasoning"
    name = "思考参数"
    description = "thinking / reasoning_effort 是否生效（需要模型配置 reasoning: true）"

    def run(self):
        cid, name = "reasoning.signal", "思考参数生效"
        if not self.ctx.model_cfg.get("reasoning"):
            return [Check(cid, name, "params", SKIP, "模型未标记为思考模型；配置 reasoning: true 后启用")]
        proto = self.ctx.adapter.protocol
        extra_body = self.ctx.model_cfg.get("extra_body") or {}
        user_budget = 0
        if proto == "anthropic" and isinstance(extra_body.get("thinking"), dict):
            user_budget = int(extra_body["thinking"].get("budget_tokens") or 0)
        budget = int(self.opts.get("budget_tokens") or self.ctx.model_cfg.get("reasoning_budget")
                     or user_budget or 1024)
        extra = self.thinking_extra(proto, budget)
        if extra is None:
            return [Check(cid, name, "params", SKIP, f"协议 {proto} 的思考参数因模型而异，请在 extra_body 里显式配置后手动核对")]
        max_tokens = max(self.ctx.max_tokens, budget + 512) if proto == "anthropic" else self.ctx.max_tokens
        r = self.call("bat_ball", Call(user(QUESTION), max_tokens=max_tokens, extra=extra))
        if not r.ok:
            return [self.failed_call(cid, name, "params", r, "(thinking 参数)")]
        signalled = bool(r.reasoning.strip()) or (r.reasoning_tokens or 0) > 0
        right = any(k in r.text.lower() for k in CORRECT)
        m = {"reasoning_chars": len(r.reasoning), "reasoning_tokens": r.reasoning_tokens,
             "output_tokens": r.output_tokens, "answer": r.text[:80], "correct": right}
        if signalled:
            note = "" if right else "（答案错误，但思考链路存在）"
            return [Check(cid, name, "params", PASS,
                          f"返回思考内容 {len(r.reasoning)} 字 / {r.reasoning_tokens or 0} reasoning tokens{note}", metrics=m)]
        if right:
            return [Check(cid, name, "params", WARN,
                          "答案正确，但响应和 usage 都没有思考痕迹，无法确认 thinking 是否生效", metrics=m)]
        return [Check(cid, name, "params", FAIL,
                      f"没有思考内容也没有 reasoning_tokens，thinking / reasoning_effort 疑似被丢弃，答案 {r.text.strip()[:60]!r}",
                      metrics=m)]

    def thinking_extra(self, proto: str, budget: int) -> dict | None:
        effort = self.opts.get("effort") or self.ctx.model_cfg.get("reasoning_effort") or "low"
        if proto in ("openai_chat", "azure_openai"):
            return {"reasoning_effort": effort}
        if proto == "openai_responses":
            return {"reasoning": {"effort": effort}}
        if proto == "anthropic":
            return {"thinking": {"type": "enabled", "budget_tokens": budget}}
        if proto == "gemini":
            return {"generationConfig": {"thinkingConfig": {"includeThoughts": True, "thinkingBudget": budget}}}
        return None
