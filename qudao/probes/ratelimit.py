"""限流与并发：供应商实际给多少并发、被限流时表现如何。

两个关心点：
  1. **真实并发上限**：逐步提高并发，看多少个请求会被 429/503 拒绝；
  2. **限流是否规范**：被限流时应该返回 429 + Retry-After，而不是 500 或直接把连接断掉。
     返回 500 / 超时 = 规范性问题（客户端会误判成故障）。
"""
from __future__ import annotations

import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

from .base import FAIL, PASS, SKIP, WARN, Call, Check, Probe, register, user

PROMPT = "Reply with exactly: OK"


@register
class RateLimit(Probe):
    id = "ratelimit"
    name = "限流与并发"
    description = "真实并发上限、被限流时是否规范（429 + Retry-After 而不是 500）"

    def run(self):
        levels = [int(x) for x in (self.opts.get("levels") or [1, 4, 8])]
        checks, results = [], {}
        for n in levels:
            rs = self._blast(n)
            ok = sum(1 for r in rs if r.ok)
            limited = sum(1 for r in rs if r.status == 429)
            broken = sum(1 for r in rs if r.status in (0, 500, 502, 503, 504))
            results[n] = {"ok": ok, "limited": limited, "broken": broken}
            m = {"concurrency": n, **results[n], "status": dict(Counter(str(r.status) for r in rs))}
            if broken and not ok:
                checks.append(Check("ratelimit.concurrent", "并发可用性", "availability", FAIL,
                                    f"并发 {n}：{broken} 个请求 5xx/超时，{limited} 个 429", metrics=m))
                break
            if ok == n:
                continue  # 这级完全扛住，继续加压
            if limited and not broken:
                checks.append(Check("ratelimit.concurrent", "并发可用性", "availability", PASS,
                                    f"并发 {n}：{ok} 成功、{limited} 被规范限流（429）", metrics=m))
            else:
                checks.append(Check("ratelimit.concurrent", "并发可用性", "availability", WARN,
                                    f"并发 {n}：{ok} 成功、{broken} 个是 5xx/超时（非规范限流）", metrics=m))
            break
        if not checks:
            top = max(levels)
            checks.append(Check("ratelimit.concurrent", "并发可用性", "availability", PASS,
                                f"并发 {top} 全部成功", metrics={"concurrency": top, **results[top]}))
        # 限流规范性
        all_broken = sum(r["broken"] for r in results.values())
        checks.append(Check("ratelimit.honesty", "限流是否规范", "protocol",
                            PASS if all_broken == 0 else WARN,
                            "没出现 5xx/超时，限流规范" if all_broken == 0
                            else f"出现 {all_broken} 个 5xx/超时，应返回 429 + Retry-After",
                            metrics={"levels": results}))
        return checks

    def _blast(self, n):
        def one(i):
            return self.call(f"conc{i}", Call(user(PROMPT), max_tokens=8))
        with ThreadPoolExecutor(max_workers=n) as ex:
            return list(ex.map(one, range(n)))