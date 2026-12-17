"""缓存命中与并发压测（成功率、TTFT 分位、吞吐）。"""
from __future__ import annotations

import random
import statistics
import time
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from .base import FAIL, PASS, SKIP, WARN, Call, Check, Probe, register, user

WORDS = ["red", "blue", "green", "amber", "violet", "silver", "fox", "otter", "heron", "lynx", "falcon", "panda",
         "Lisbon", "Kyoto", "Lima", "Oslo", "Cairo", "Quito"]


def long_prefix(tokens: int) -> str:
    rnd = random.Random(uuid.uuid4().int)
    lines = [f"[qudao cache session {uuid.uuid4()}]"]
    for i in range(tokens // 14):
        lines.append(f"Fact {i}: the {rnd.choice(WORDS[:6])} {rnd.choice(WORDS[6:12])} number {i} lives in {rnd.choice(WORDS[12:])}.")
    return "\n".join(lines)


@register
class Cache(Probe):
    id = "cache"
    name = "提示缓存"
    description = "相同长前缀重复请求，是否命中缓存并在 usage 中体现"

    def run(self):
        system = long_prefix(int(self.opts.get("prefix_tokens", 6000))) + "\nAnswer in one short sentence."
        gap = float(self.opts.get("gap_s", 3))
        rs = []
        for i in range(int(self.opts.get("repeats", 3))):
            if i:
                time.sleep(gap)
            r = self.call(f"repeat{i}", Call(user("What does fact 3 say?"), system=system, cache_system=True,
                                             max_tokens=self.ctx.max_tokens))
            if not r.ok:
                return [self.failed_call("cache.hit", "缓存命中", "billing", r)]
            rs.append(r)
        m = {"input": [r.input_tokens for r in rs], "cached": [r.cached_tokens for r in rs],
             "cache_write": [r.cache_write_tokens for r in rs]}
        checks = []
        later = [r.cached_tokens for r in rs[1:] if r.cached_tokens is not None]
        if not later:
            # 有缓存字段但渠道完全没上报：无法判断（保持 WARN，并标明"无该字段"）
            checks.append(Check("cache.hit", "缓存命中", "billing", WARN,
                                "usage 里没有缓存字段，无法判断该渠道是否支持缓存",
                                metrics={**m, "hit_ratio": None, "cache_field": False}))
        elif max(later) > 0:
            best = max(rs[1:], key=lambda r: r.cached_tokens or 0)
            hit, inp = best.cached_tokens or 0, best.input_tokens or 0
            # Anthropic / Bedrock 的 input_tokens 不含缓存部分；OpenAI / Gemini 的包含
            whole = inp + hit if self.ctx.adapter.protocol in ("anthropic", "bedrock") else inp
            ratio = hit / max(whole, 1)
            checks.append(Check("cache.hit", "缓存命中", "billing", PASS,
                                f"命中 {best.cached_tokens} tokens（约 {ratio:.0%}）",
                                metrics={**m, "hit_ratio": round(ratio, 3), "cache_field": True}))
        else:
            # 关键：未命中也要给出 0%，否则报告里会显示成"-"，看起来像"没测"
            checks.append(Check("cache.hit", "缓存命中", "billing", FAIL,
                                f"{len(rs)} 次相同长前缀请求都没有命中缓存（渠道未透传或不支持缓存）",
                                metrics={**m, "hit_ratio": 0.0, "cache_field": True}))
        if self.ctx.adapter.protocol in ("anthropic", "bedrock"):
            w = rs[0].cache_write_tokens
            checks.append(Check("cache.write", "缓存写入计量", "billing", PASS if w else WARN,
                                f"首次写入 {w} tokens" if w else "首次请求没有 cache_creation/cacheWrite 计量", metrics=m))
        return checks


def pct(vals, p):
    if not vals:
        return None
    vals = sorted(vals)
    k = (len(vals) - 1) * p / 100
    lo = int(k)
    hi = min(lo + 1, len(vals) - 1)
    return round(vals[lo] + (vals[hi] - vals[lo]) * (k - lo), 3)


def linear(v, good, bad):
    """越小越好的指标映射为 0..1。"""
    if v is None:
        return None
    if v <= good:
        return 1.0
    if v >= bad:
        return 0.0
    return round(1 - (v - good) / (bad - good), 3)


@register
class Load(Probe):
    id = "load"
    name = "并发压测"
    description = "N 个流式请求、C 并发：成功率、TTFT/总耗时分位、吞吐、错误分布"

    def run(self):
        n, c = int(self.opts.get("requests", 20)), int(self.opts.get("concurrency", 5))
        th = self.ctx.thresholds
        prompt = self.opts.get("prompt", "Write two paragraphs (about 120 words) about the sea.")

        def one(i):
            return self.call(f"req{i}", Call(user(prompt), stream=True, max_tokens=self.ctx.max_tokens))

        t0 = time.perf_counter()
        with ThreadPoolExecutor(c) as ex:
            rs = list(ex.map(one, range(n)))
        wall = time.perf_counter() - t0
        ok = [r for r in rs if r.ok]
        rate = len(ok) / n
        errs = Counter(str(r.status) for r in rs if not r.ok)
        sample = next((r.error[:160] for r in rs if not r.ok), "")
        fake_span = float(self.opts.get("fake_span_s", 0.3))

        def fake(r):
            # 内容足够多却几乎瞬间全部到达：上游先非流式生成完再拆块，TTFT/吞吐都不可信
            return (r.output_tokens or len(r.text) // 4) >= 40 and (r.stream_span or 0) < fake_span

        real = [r for r in ok if not fake(r)]
        fake_n = len(ok) - len(real)
        ttft = [r.ttft for r in ok if r.ttft is not None]
        total = [r.total for r in ok]
        tps = [((r.output_tokens or len(r.text) // 4) / max(r.total - (r.ttft or 0), 1e-3)) for r in real]
        m = {"n": n, "concurrency": c, "success": len(ok), "rate": round(rate, 4), "errors": dict(errs),
             "fake_stream": fake_n, "fake_ratio": round(fake_n / len(ok), 3) if ok else 0,
             "ttft_p50": pct(ttft, 50), "ttft_p90": pct(ttft, 90), "ttft_p99": pct(ttft, 99),
             "total_p50": pct(total, 50), "total_p90": pct(total, 90),
             "tps_p50": pct(tps, 50), "rpm": round(n / wall * 60, 1), "wall_s": round(wall, 2)}
        st = PASS if rate >= 0.99 else WARN if rate >= 0.9 else FAIL
        checks = [Check("load.success", "请求成功率", "availability", st,
                        f"{len(ok)}/{n} 成功" + (f"，错误 {dict(errs)}：{sample}" if errs else ""), score=rate, metrics=m)]
        if not ttft:
            checks.append(Check("load.ttft", "首字延迟 TTFT", "latency", FAIL, "没有成功的请求", metrics=m))
            return checks
        g, b = th.get("ttft_good", 2), th.get("ttft_bad", 10)
        s50, s90 = linear(m["ttft_p50"], g, b), linear(m["ttft_p90"], g * 1.5, b * 1.5)
        fake_note = f"；{fake_n}/{len(ok)} 个请求为假流式，TTFT 实为完整响应时间" if fake_n else ""
        ttft_score = round(0.7 * s50 + 0.3 * s90, 3)
        if fake_n and fake_n / len(ok) >= 0.5:
            ttft_score = round(ttft_score * 0.5, 3)
        checks.append(Check("load.ttft", "首字延迟 TTFT", "latency",
                            PASS if (ttft_score >= 0.8 and not fake_note) else WARN if ttft_score > 0.3 else FAIL,
                            f"p50 {m['ttft_p50']}s / p90 {m['ttft_p90']}s / p99 {m['ttft_p99']}s（达标线 {g}s）{fake_note}",
                            score=ttft_score, metrics=m))
        tg, tb = th.get("tps_good", 40), th.get("tps_bad", 8)
        if not tps:
            checks.append(Check("load.tps", "输出速度", "latency", FAIL,
                                f"全部 {len(ok)} 个成功请求都是假流式，输出速度无法测量", score=0.0, metrics=m))
            return checks
        v = m["tps_p50"] or 0
        stps = 1.0 if v >= tg else 0.0 if v <= tb else round((v - tb) / (tg - tb), 3)
        checks.append(Check("load.tps", "输出速度", "latency", PASS if stps >= 0.8 else WARN if stps > 0.3 else FAIL,
                            f"p50 {v:.1f} tok/s（达标线 {tg}）" + (f"，已剔除 {fake_n} 个假流式请求" if fake_n else ""),
                            score=stps, metrics=m))
        spread = (m["ttft_p90"] or 0) / max(m["ttft_p50"] or 1e-3, 1e-3)
        checks.append(Check("load.stability", "延迟稳定性", "latency", PASS if spread <= 2 else WARN if spread <= 4 else FAIL,
                            f"p90/p50 = {spread:.1f}", metrics=m))
        return checks
