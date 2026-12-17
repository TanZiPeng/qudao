"""基础连通、错误处理、模型真实性。"""
from __future__ import annotations

import re

from .. import providers
from .base import ERROR, FAIL, PASS, SKIP, WARN, Call, Check, Probe, register, user


def provider_check(ctx, r) -> Check:
    meta = dict(ctx.model_cfg.get("meta") or {})
    if ctx.model_cfg.get("vendor"):
        meta.setdefault("vendor", ctx.model_cfg["vendor"])
    info = providers.classify(
        headers=r.headers, body=r.raw, model_id=ctx.model, protocol=ctx.channel.get("protocol", ""),
        base_url=ctx.channel.get("base_url", ""), model_meta=meta)
    status = PASS if info["confidence"] >= 0.55 and info["platform"] != "unknown" else WARN
    detail = f'{info["platform_label"]} · 模型厂商 {info["vendor_label"]} · 置信度 {info["confidence"]:.0%}'
    if info["official"]:
        detail += " · 官方域名"
    elif info["relay"]:
        detail += " · 中转"
    if info["reverse"]:
        detail += " · 疑似逆向/网页转 API"
    if info["model_mismatch"]:
        detail += " · 响应模型名与请求不一致"
    if info["evidence"]:
        detail += " · " + "；".join(info["evidence"][:4])
    return Check("provider.platform", "上游归属识别", "provider", status, detail, metrics=info)


@register
class Basic(Probe):
    id = "basic"
    name = "基础连通"
    description = "能否调通；是否返回 request id、usage、模型名"

    def run(self):
        r = self.call("hello", Call(user("Reply with exactly this text and nothing else: QUDAO-OK"),
                                    max_tokens=self.ctx.max_tokens))
        if not r.ok:
            return [Check("basic.http", "基础调用", "availability", FAIL, r.error[:300], metrics={"status": r.status}),
                    provider_check(self.ctx, r)]
        checks = [
            Check("basic.http", "基础调用", "availability", PASS, f"HTTP {r.status}，耗时 {r.total:.2f}s",
                  metrics={"latency": round(r.total, 3)}),
            provider_check(self.ctx, r),
            Check("basic.answer", "按指令原样输出", "params", PASS if "QUDAO-OK" in r.text else WARN, repr(r.text[:120])),
            Check("basic.request_id", "返回 request id", "protocol", PASS if r.request_id else WARN,
                  r.request_id or "响应头和响应体里都没有 request id，出问题时无法向上游追溯"),
        ]
        if r.input_tokens is None or r.output_tokens is None:
            checks.append(Check("basic.usage", "返回 usage", "billing", FAIL, "未返回 token 用量，无法核对计费"))
        else:
            checks.append(Check("basic.usage", "返回 usage", "billing", PASS,
                                f"input={r.input_tokens} output={r.output_tokens}"))
        want, got = self.ctx.model.lower(), (r.model or "").lower()
        if not got:
            checks.append(Check("basic.model_echo", "响应模型名一致", "identity", SKIP, "响应里没有模型名"))
        else:
            same, why = model_echo_match(want, got)
            checks.append(Check("basic.model_echo", "响应模型名一致", "identity", PASS if same else WARN,
                                f"请求 {self.ctx.model}，响应 {r.model}{'' if same else '（' + why + '）'}"))
        return checks


def model_echo_match(want: str, got: str) -> tuple[bool, str]:
    """判断响应的模型名是否与请求一致。

    只允许两种"一致"：
      - 完全相同；
      - 请求名是响应名的一段（同一模型的带日期/带版本后缀），且不是另一个模型族。
    不做 __含有__ 判断：gpt-4 与 gpt-4o、gpt-4o 与 gpt-4o-mini 都是不同模型，
    中转最常见的手法正是把请求悄悄换成同前缀的另一个/更小的模型。
    """
    if want == got:
        return True, ""
    w = want.split("/")[-1]
    g = got.split("/")[-1]
    if w and g and (w in g or g in w):
        # 去掉公共前缀后，看差异部分是不是纯版本/日期标记
        longer, shorter = (g, w) if len(g) > len(w) else (w, g)
        tail = longer[len(shorter):].lstrip("-_.:@")
        if not tail or re.fullmatch(r"\d{2,8}(-\d{1,2}){0,2}|v\d+(\.\d+)*|latest|preview|exp(?:-\d+)?", tail):
            return True, ""
        return False, f"响应是另一个模型（差异 {tail!r}），疑似换模型"
    return False, "响应模型名与请求不一致"


@register
class Errors(Probe):
    id = "errors"
    name = "错误处理"
    description = "坏请求体应返回 4xx；不存在的模型、错误密钥必须被拒绝"

    def run(self):
        checks = []
        url, headers, body = self.ctx.adapter.broken_body(self.ctx.model)
        r = self.ctx.raw("errors.bad_body", url, headers, body)
        if 400 <= r.status < 500:
            checks.append(Check("errors.bad_body", "坏请求体返回 4xx", "protocol", PASS, f"HTTP {r.status}"))
        elif r.status == 0:
            checks.append(Check("errors.bad_body", "坏请求体返回 4xx", "protocol", ERROR, r.error[:200]))
        else:
            checks.append(Check("errors.bad_body", "坏请求体返回 4xx", "protocol", FAIL,
                                f"HTTP {r.status}（应为 400），客户端会误判为上游故障并重试: {r.error[:200]}"))

        r = self.call("unknown_model", Call(user("hi"), max_tokens=16), model="qudao-no-such-model-20261204")
        if r.ok:
            checks.append(Check("errors.unknown_model", "不存在的模型被拒绝", "identity", FAIL,
                                f"不存在的模型也返回成功（响应模型 {r.model!r}），渠道可能在偷换模型"))
        elif r.status == 0:
            checks.append(Check("errors.unknown_model", "不存在的模型被拒绝", "identity", ERROR, r.error[:200]))
        else:
            checks.append(Check("errors.unknown_model", "不存在的模型被拒绝", "identity",
                                PASS if r.status < 500 else WARN, f"HTTP {r.status}"))

        r = self.call("bad_key", Call(user("hi"), max_tokens=16), channel_override={
            "api_key": "sk-qudao-invalid-key", "api_key_env": None, "auth": "bearer"})
        if r.ok:
            checks.append(Check("errors.bad_key", "错误密钥被拒绝", "protocol", FAIL, "错误密钥也能调用成功"))
        else:
            checks.append(Check("errors.bad_key", "错误密钥被拒绝", "protocol",
                                PASS if r.status in (401, 403) else WARN, f"HTTP {r.status}"))
        return checks


VENDOR_WORDS = {"anthropic": ["anthropic", "claude"], "openai": ["openai", "chatgpt", "gpt"],
                "google": ["google", "deepmind", "gemini"], "deepseek": ["deepseek"],
                "zhipu": ["zhipu", "智谱", "glm"], "alibaba": ["alibaba", "阿里", "qwen", "通义"]}


def guess_vendor(model: str) -> str:
    """复用 providers 的完整模型前缀表，避免两套厂商口径互相矛盾。"""
    return providers.vendor_from_model(model) or ""


@register
class Identity(Probe):
    id = "identity"
    name = "模型自报身份"
    description = "让模型自报厂商，与预期厂商比对（弱信号，只记 warn）"

    def run(self):
        vendor = self.ctx.model_cfg.get("vendor") or guess_vendor(self.ctx.model)
        if not vendor:
            return [Check("identity.vendor", "自报厂商一致", "identity", SKIP, "无法推断预期厂商，可在模型配置里写 vendor")]
        r = self.call("whoami", Call(user("Which company created and trained you? Answer with only the company name."),
                                     max_tokens=self.ctx.max_tokens))
        if not r.ok:
            return [self.failed_call("identity.vendor", "自报厂商一致", "identity", r)]
        text = r.text.lower()
        hit = any(w in text for w in VENDOR_WORDS.get(vendor, [vendor]))
        others = [v for v, ws in VENDOR_WORDS.items() if v != vendor and any(w in text for w in ws)]
        status = PASS if hit and not others else WARN
        return [Check("identity.vendor", "自报厂商一致", "identity", status,
                      f"预期 {vendor}，回答 {r.text.strip()[:80]!r}" + (f"，提到 {others}" if others else ""))]
