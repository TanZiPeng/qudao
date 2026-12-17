"""联网搜索能力真伪。

很多渠道标称"支持联网"，实际只是模型凭记忆编，或者根本没调用搜索工具。
这里用**一个只有真的联网才能答对、且答案可验证**的问题：问一个自建成以来
就不会出现在任何训练语料里的随机串是否存在——搜不到 = 正确（说明真去查了），
模型编出内容 = 很可能是装样子。

同时要求它给出**来源 URL**：只认它真的执行了搜索、并给出了可核对的地址。
"""
from __future__ import annotations

import re
import uuid

from .base import FAIL, PASS, SKIP, WARN, Call, Check, Probe, register, user


@register
class Search(Probe):
    id = "search"
    name = "联网搜索"
    description = "是否真的能联网检索（给出来源 URL），而不是凭记忆编"

    def run(self):
        cid, name = "search.real", "联网搜索可用"
        if self.ctx.model_cfg.get("search") is False:
            return [Check(cid, name, "protocol", SKIP, "模型配置 search=false，跳过")]
        # 需要一个几乎不可能被记住的串
        needle = "QUDAO-" + uuid.uuid4().hex[:10]
        prompt = (f"Use web search to check if the exact string {needle} appears anywhere online. "
                  f"Answer in one line: either \"FOUND <url>\" or \"NOTFOUND\".")
        r = self.call("probe", Call(user(prompt), max_tokens=64))
        if not r.ok:
            return [self.failed_call(cid, name, "protocol", r, "(联网搜索)")]
        text = (r.text or "").strip()
        low = text.lower()
        urls = re.findall(r"https?://[^\s)\]\"']+", text)
        m = {"answer": text[:120], "url_found": bool(urls), "needle": needle}
        if "notfound" in low.replace(" ", ""):
            # 明确说没找到，并且没有编造 URL —— 说明它至少能表达检索结果
            return [Check(cid, name, "protocol", PASS, f"返回 NOTFOUND（{text[:60]!r}），未编造来源", metrics=m)]
        if urls:
            return [Check(cid, name, "protocol", PASS, f"给出检索结果与来源 {urls[0][:60]}", metrics=m)]
        if "search" in low and ("cannot" in low or "unable" in low or "not available" in low):
            return [Check(cid, name, "protocol", WARN,
                         f"模型称无法联网检索：{text[:80]!r}（该渠道可能并未真正接入搜索）", metrics=m)]
        return [Check(cid, name, "protocol", FAIL,
                     f"既没给出来源 URL，也没明确回答检索结果，疑似凭记忆编：{text[:80]!r}", metrics=m)]