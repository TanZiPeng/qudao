"""统一的请求 / 响应 / 检查结果数据结构。各协议适配器负责与这些结构互相转换。"""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any

# 检查状态与得分
PASS, WARN, FAIL, SKIP, ERROR = "pass", "warn", "fail", "skip", "error"
STATUS_SCORE = {PASS: 1.0, WARN: 0.5, FAIL: 0.0}


@dataclass
class Call:
    """协议无关的一次模型调用。

    messages 使用中立格式:
      {"role": "user", "content": "..."}
      {"role": "assistant", "content": "...", "tool_calls": [{"id","name","arguments"}], "raw": {...}}
      {"role": "tool", "tool_call_id": "...", "name": "...", "content": "..."}
    assistant 消息里的 raw 是上一轮的原生响应（例如 Gemini 的 thoughtSignature），同协议回传时原样使用。
    """
    messages: list
    system: str | None = None
    max_tokens: int | None = 512
    temperature: float | None = None
    top_p: float | None = None
    stop: list | None = None
    seed: int | None = None
    tools: list | None = None          # [{"name","description","parameters"}]
    tool_choice: Any = None            # "auto" | "required" | {"name": "..."}
    json_schema: dict | None = None    # {"name": "...", "schema": {...}}
    stream: bool = False
    cache_system: bool = False         # 对 system 打缓存标记（Anthropic / Bedrock 需要显式标记）
    logprobs: bool = False             # 请求返回 token 级对数概率（换模型分布比对用）
    extra: dict = field(default_factory=dict)  # 原样合并进请求体


@dataclass
class Result:
    ok: bool = False
    status: int = 0
    text: str = ""
    reasoning: str = ""
    tool_calls: list = field(default_factory=list)  # {"id","name","arguments"(dict|None),"arguments_raw"}
    finish_reason: str = ""      # 归一化: stop | length | tool_calls | filter | other
    raw_finish: str = ""
    input_tokens: int | None = None
    output_tokens: int | None = None
    cached_tokens: int | None = None
    cache_write_tokens: int | None = None
    reasoning_tokens: int | None = None  # 思考 token（OpenAI reasoning_tokens / Gemini thoughtsTokenCount）
    logprobs: list = field(default_factory=list)  # [{"token","logprob","top":[{token,logprob}]}]，换模型比对用
    model: str = ""
    request_id: str = ""
    first_byte: float | None = None
    ttft: float | None = None    # 流式: 首个内容块的时间
    total: float = 0.0
    chunks: int = 0
    stream_span: float | None = None  # 首个到最后一个内容块的时间跨度，用于识别假流式
    error: str = ""
    headers: dict = field(default_factory=dict)
    assistant_raw: Any = None
    raw: Any = None
    raw_events: list = field(default_factory=list)  # 流式原始事件抽样（前 4 + 后 3），上游指纹用

    def assistant_message(self) -> dict:
        return {"role": "assistant", "content": self.text, "tool_calls": self.tool_calls, "raw": self.assistant_raw}


@dataclass
class Check:
    id: str
    name: str
    category: str
    status: str
    detail: str = ""
    score: float | None = None  # 为空时按 status 计分
    metrics: dict = field(default_factory=dict)

    def value(self) -> float | None:
        if self.score is not None:
            return self.score
        return STATUS_SCORE.get(self.status)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["value"] = self.value()
        return d


def parse_args(raw: Any) -> tuple[dict | None, str]:
    """工具参数可能是 dict 或 JSON 字符串，统一成 (dict|None, 原始字符串)。"""
    if isinstance(raw, dict):
        return raw, json.dumps(raw, ensure_ascii=False)
    if raw is None or raw == "":
        return {}, ""
    try:
        v = json.loads(raw)
        return (v if isinstance(v, dict) else None), raw
    except (TypeError, ValueError):
        return None, str(raw)


FINISH_MAP = {
    # OpenAI / Azure
    "stop": "stop", "length": "length", "tool_calls": "tool_calls", "function_call": "tool_calls",
    "content_filter": "filter",
    # OpenAI Responses
    "completed": "stop", "incomplete": "length", "max_output_tokens": "length", "failed": "other",
    # Anthropic / Bedrock
    "end_turn": "stop", "max_tokens": "length", "stop_sequence": "stop", "tool_use": "tool_calls",
    "guardrail_intervened": "filter", "content_filtered": "filter",
    # Gemini
    "STOP": "stop", "MAX_TOKENS": "length", "SAFETY": "filter", "RECITATION": "filter",
}


def norm_finish(raw: str | None) -> str:
    if not raw:
        return ""
    return FINISH_MAP.get(raw, "other")


def content_parts(content: Any) -> list[dict]:
    """把消息内容统一成部件列表。

    字符串 -> [{"type": "text", "text": ...}]
    列表   -> 原样返回（可含 {"type": "image", "media_type": ..., "data": base64}）
    """
    if isinstance(content, str):
        return [{"type": "text", "text": content}] if content else []
    if isinstance(content, list):
        return [p for p in content if isinstance(p, dict)]
    return []


def content_text(content: Any) -> str:
    """取消息里的文本部分（用于日志、判断）。"""
    return "".join(p.get("text", "") for p in content_parts(content) if p.get("type") == "text")
