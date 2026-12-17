"""探针基类。一个探针 = 一组相关的检查项，run() 返回 Check 列表。"""
from __future__ import annotations

from ..core import ERROR, FAIL, PASS, SKIP, WARN, Call, Check, Result  # noqa: F401

PROBES: dict[str, type["Probe"]] = {}


def register(cls):
    PROBES[cls.id] = cls
    return cls


class Probe:
    id = ""
    name = ""
    description = ""

    def __init__(self, ctx):
        self.ctx = ctx
        self.opts = ctx.cfg.get("probes", {}).get(self.id, {})

    def run(self) -> list[Check]:
        raise NotImplementedError

    # 小工具
    def call(self, case: str, call: Call, **kw) -> Result:
        return self.ctx.call(f"{self.id}.{case}", call, **kw)

    def failed_call(self, cid: str, name: str, cat: str, r: Result, hint: str = "") -> Check:
        """请求本身失败时：4xx 记为 warn（渠道显式拒绝，非静默丢参），其余记为 error。"""
        if 400 <= r.status < 500:
            return Check(cid, name, cat, WARN, f"渠道显式拒绝该参数/请求 {hint}: {r.error[:200]}")
        return Check(cid, name, cat, ERROR, f"请求失败: {r.error[:200]}")


def user(text: str) -> list:
    return [{"role": "user", "content": text}]
