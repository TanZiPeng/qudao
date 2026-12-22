"""模型家族能力表：哪些参数"这个模型本来就不支持"，而不是"渠道丢了"。

这是判据而非猜测：
  - Claude 新一代（Opus 5 / Sonnet 5 及以后）**不接受 temperature**：请求带了这个参数，
    模型会忽略它、或报 400。因此：
      * 如果渠道声称是这些模型，却让 temperature 正常生效 -> 说明后端不是那个模型（换模型证据）；
      * 如果渠道明确 4xx 拒绝 temperature -> 行为正确，应当 PASS 而不是"参数被丢"。
  - 反过来，老模型（Claude 3/4 系、GPT 全系）接受 temperature，丢掉才是问题。

设计原则：**判据显式写在这里，探针只读取**。要加新模型家族只改这一处。
"""
from __future__ import annotations

import re

# 模型家族 -> 不支持的参数集合。
# 匹配方式：正则会在"去掉厂商前缀后的模型名"上做 search。
NO_TEMPERATURE = (
    # Claude 5 代及以后：opus-5 / sonnet-5 / sonnet-5-5 / sonnet-5.5 / claude-5-sonnet …
    # 注意不能匹配 opus-4-5（4 代仍支持），所以要求 5+ 出现在型号末尾段或作为主版本
    r"^claude-(?:opus|sonnet|haiku)-(?:5|6|[7-9]|\d{2,})(?:[-.]\d+)*$",
    r"^claude-(?:5|6|[7-9]|\d{2,})(?:[-.]\d+)?-(?:opus|sonnet|haiku)$",
)


def _bare_model(model_id: str) -> str:
    """去掉 / 前缀与 Bedrock 复合前缀，便于做家族匹配。"""
    m = (model_id or "").lower().strip()
    m = m.split("/")[-1]
    m = re.sub(r"^(us|eu|apac|us-gov|global)\.", "", m)
    m = re.sub(r"^anthropic\.", "", m)
    m = re.sub(r"-v\d+(:\d+)?$", "", m)
    return m


def supports_temperature(model_id: str) -> bool:
    """该模型是否支持 temperature 参数。未知模型返回 True（不冤枉渠道）。"""
    bare = _bare_model(model_id)
    for pat in NO_TEMPERATURE:
        if re.search(pat, bare):
            return False
    return True


def temperature_expectation(model_id: str) -> str:
    """给报告用的可读说明。"""
    if supports_temperature(model_id):
        return "该模型支持 temperature，参数被丢弃即为异常"
    return "该模型（Claude 新代）本就不支持 temperature，接受该参数反而是换模型的可疑信号"