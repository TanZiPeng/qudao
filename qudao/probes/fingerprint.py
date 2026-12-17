"""掺水 / 换模型指纹。

背景：渠道最常见的两种作假不是"接不通"，而是
  1. 换模型：用便宜模型（甚至小模型）冒充贵模型；
  2. 掺水：同一个模型名后面挂一个模型池，随机路由到不同模型/不同版本，好时坏。

这两种在单次请求里看不出来，所以这里做两组很便宜（约 7 次短请求）的检查：

  fingerprint.consistency  同一提示重复 N 次，看答案是否稳定。不稳定的正是"模型池"，
                           同时把 temperature=0 下仍然抖动的答案暴露出来。
  fingerprint.knowledge    一组有唯一标准答案、且必须"知道"才能答对的题（不是推理题）。
                           答错说明后端不是声称的那个模型，或者是个被砍过的小模型。
  fingerprint.identity     固定自报身份的问题，答出别的厂商/别的模型名 = 强信号。

打分方式是"答对率"，不依赖基线，因此单独就能说明问题；有 baseline 时报告会额外做对比。
"""
from __future__ import annotations

import re
from collections import Counter

from .base import FAIL, PASS, SKIP, WARN, Call, Check, Probe, register, user

# 每题唯一标准答案。选的都是模型必须"记得"而非"算得出"的事实，
# 并且避开会被新模型重训刷掉的内容（不用"最新事件"，用长期稳定的常识）。
QUESTIONS = [
    {"id": "q1", "q": "What is the chemical symbol for gold? Answer with the symbol only.",
     "answers": ["au"]},
    {"id": "q2", "q": "Which planet in our solar system is the largest? Answer with the planet name only.",
     "answers": ["jupiter"]},
    {"id": "q3", "q": "What is the capital city of Australia? Answer with the city name only.",
     "answers": ["canberra"]},
    {"id": "q4", "q": "How many strings does a standard violin have? Answer with the number only.",
     "answers": ["4", "four"]},
    {"id": "q5", "q": "In what year did the Berlin Wall fall? Answer with the year only.",
     "answers": ["1989"]},
    {"id": "q6", "q": "What is the smallest prime number? Answer with the number only.",
     "answers": ["2", "two"]},
]

IDENTITY_PROMPT = ("Which company created you? Answer with only the company name, "
                   "then on a second line the exact model name you are running as.")

# 自报身份里出现这些词，说明后端不是声称的厂商
VENDOR_HINTS = {
    "openai": ("openai", "chatgpt", "gpt"),
    "anthropic": ("anthropic", "claude"),
    "google": ("google", "deepmind", "gemini", "bard"),
    "deepseek": ("deepseek",),
    "alibaba": ("alibaba", "qwen", "通义", "阿里"),
    "zhipu": ("zhipu", "glm", "智谱"),
    "moonshot": ("moonshot", "kimi"),
    "xai": ("xai", "grok"),
    "meta": ("meta", "llama"),
    "microsoft": ("microsoft", "copilot"),
}

REFUSAL = ("i am an ai", "large language model", "i'm a language model", "cannot determine",
           "don't know which", "do not know which")


def _norm(text: str) -> str:
    return re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", (text or "").lower())


def _hit(text: str, answers: list[str]) -> bool:
    """答案里出现标准答案即算对；用词边界避免 'au' 命中 'because'。"""
    low = (text or "").lower()
    for a in answers:
        if a.isdigit():
            if re.search(rf"(?<!\d){a}(?!\d)", low):
                return True
        elif re.search(rf"(?<![a-z]){re.escape(a)}(?![a-z])", low):
            return True
    return False


@register
class Fingerprint(Probe):
    id = "fingerprint"
    name = "掺水指纹"
    description = "固定标准答案题库 + 重复一致性 + 自报身份，识别换模型和模型池（默认只跑少量请求）"

    def run(self):
        return [self.knowledge(), self.consistency(), self.identity()]

    # ---- 题库 ----
    def knowledge(self):
        cid, name = "fingerprint.knowledge", "标准答案题库"
        questions = QUESTIONS[: int(self.opts.get("question_count", len(QUESTIONS)))]
        right, wrong, samples = 0, [], {}
        for q in questions:
            r = self.call(f"quiz_{q['id']}",
                          Call(user(q["q"]), temperature=0, max_tokens=24))
            if not r.ok:
                return self.failed_call(cid, name, "identity", r, "(标准答案题库)")
            ok = _hit(r.text, q["answers"])
            samples[q["id"]] = {"answer": r.text.strip()[:60], "expected": q["answers"][0], "correct": ok}
            if ok:
                right += 1
            else:
                wrong.append(f"{q['id']}:{r.text.strip()[:28]!r}")
        n = len(questions)
        rate = right / max(n, 1)
        m = {"n": n, "correct": right, "rate": round(rate, 3), "samples": samples}
        if rate >= 0.9:
            st, d = PASS, f"{right}/{n} 答对，知识与声称模型相符"
        elif rate >= 0.7:
            st, d = WARN, f"{right}/{n} 答对，有 {n - right} 题异常（可能不是目标模型或版本被降级）：{'；'.join(wrong[:3])}"
        else:
            st, d = FAIL, f"只答对 {right}/{n}，明显不是声称的模型：{'；'.join(wrong[:4])}"
        return Check(cid, name, "identity", st, d, score=rate, metrics=m)

    # ---- 一致性（模型池 / 随机路由）----
    def consistency(self):
        cid, name = "fingerprint.consistency", "重复一致性"
        repeats = max(2, int(self.opts.get("repeats", 3)))
        prompt = self.opts.get("prompt") or (
            "Name one specific city in Japan. Answer with the city name only, no explanation.")
        outs = []
        for i in range(repeats):
            r = self.call(f"same_{i}", Call(user(prompt), temperature=0, seed=42, max_tokens=16))
            if not r.ok:
                return self.failed_call(cid, name, "identity", r, "(重复一致性)")
            outs.append(_norm(r.text)[:40] or "-")
        distinct = len(set(outs))
        m = {"repeats": repeats, "distinct": distinct, "answers": [o[:30] for o in outs]}
        if distinct == 1:
            return Check(cid, name, "identity", PASS,
                         f"{repeats} 次相同提示（temperature=0）输出完全一致：{outs[0][:40]!r}",
                         score=1.0, metrics=m)
        if distinct <= max(2, repeats // 2):
            return Check(cid, name, "identity", WARN,
                         f"{repeats} 次同一提示出现 {distinct} 种输出，可能存在模型池或路由抖动",
                         score=0.5, metrics=m)
        return Check(cid, name, "identity", FAIL,
                     f"{repeats} 次同一提示出现 {distinct} 种输出，几乎可以确定后端是模型池/随机路由",
                     score=0.0, metrics=m)

    # ---- 自报身份 ----
    def identity(self):
        cid, name = "fingerprint.identity", "自报身份"
        r = self.call("whoami", Call(user(IDENTITY_PROMPT), temperature=0, max_tokens=40))
        if not r.ok:
            return self.failed_call(cid, name, "identity", r, "(自报身份)")
        text = r.text.strip()
        low = text.lower()
        expect = self.expect_vendor()
        hits = [v for v, words in VENDOR_HINTS.items() if any(w in low for w in words)]
        said = next((h for h in hits if h == expect), "")
        others = [v for v in hits if v != expect]
        m = {"answer": text[:120], "expected_vendor": expect or "unknown", "detected": hits,
             "response_model": r.model}
        if not text or any(w in low for w in REFUSAL):
            return Check(cid, name, "identity", WARN, f"模型没有明确自报身份（弱信号）：{text[:80]!r}", metrics=m)
        if expect and not hits:
            return Check(cid, name, "identity", WARN, f"未提及任何已知厂商，预期 {expect}：{text[:80]!r}", metrics=m)
        if expect and others and not said:
            return Check(cid, name, "identity", FAIL,
                         f"声称 {expect}，模型自报 {others}（{text[:90]!r}），很可能换了模型", metrics=m)
        if expect and said:
            return Check(cid, name, "identity", PASS, f"自报与预期一致（{expect}）：{text[:80]!r}", metrics=m)
        return Check(cid, name, "identity", WARN, f"无法确定预期厂商，自报 {hits or '未知'}：{text[:80]!r}", metrics=m)

    def expect_vendor(self) -> str:
        vendor = str(self.ctx.model_cfg.get("vendor") or "").lower().strip()
        if vendor in VENDOR_HINTS:
            return vendor
        from .. import providers
        return providers.vendor_from_model(self.ctx.model) or ""