"""Anthropic Messages 协议（官方 / 中转网关的 /v1/messages）。"""
from __future__ import annotations

import json

from ..core import Call, Result, content_parts, content_text, norm_finish, parse_args
from .base import Adapter, loads, merge_roles


def anthropic_blocks(content) -> list[dict]:
    blocks = []
    for p in content_parts(content):
        if p.get("type") == "text":
            blocks.append({"type": "text", "text": p.get("text", "")})
        elif p.get("type") == "image":
            blocks.append({"type": "image", "source": {
                "type": "base64", "media_type": p.get("media_type", "image/png"), "data": p.get("data", "")}})
    return blocks


class Anthropic(Adapter):
    protocol = "anthropic"

    def url(self) -> str:
        return self.base_url + self.ch.get("path", "/v1/messages")

    def auth(self) -> dict:
        h = {"x-api-key": self.secret(), "anthropic-version": self.ch.get("anthropic_version", "2023-06-01")}
        if self.ch.get("auth_bearer"):
            h["Authorization"] = f"Bearer {self.secret()}"
        if self.ch.get("anthropic_beta"):
            h["anthropic-beta"] = self.ch["anthropic_beta"]
        return h

    @staticmethod
    def convert_messages(messages: list) -> list:
        items = []
        for m in messages:
            if m["role"] == "assistant":
                if isinstance(m.get("raw"), dict) and "content" in m["raw"]:
                    items.append({"role": "assistant", "content": m["raw"]["content"]})
                    continue
                blocks = [{"type": "text", "text": content_text(m.get("content"))}] if m.get("content") else []
                for t in m.get("tool_calls") or []:
                    blocks.append({"type": "tool_use", "id": t["id"], "name": t["name"], "input": t.get("arguments") or {}})
                items.append({"role": "assistant", "content": blocks})
            elif m["role"] == "tool":
                items.append({"role": "user", "content": [
                    {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}]})
            else:
                items.append({"role": "user", "content": anthropic_blocks(m["content"])})
        return merge_roles(items)

    def build(self, model: str, call: Call):
        body = {"model": model, "max_tokens": call.max_tokens or 1024, "messages": self.convert_messages(call.messages)}
        if call.system:
            if call.cache_system:
                body["system"] = [{"type": "text", "text": call.system, "cache_control": {"type": "ephemeral"}}]
            else:
                body["system"] = call.system
        for k in ("temperature", "top_p"):
            if getattr(call, k) is not None:
                body[k] = getattr(call, k)
        if call.stop:
            body["stop_sequences"] = call.stop
        if call.tools:
            body["tools"] = [{"name": t["name"], "description": t.get("description", ""), "input_schema": t["parameters"]}
                             for t in call.tools]
        if call.tool_choice:
            tc = call.tool_choice
            body["tool_choice"] = ({"type": "tool", "name": tc["name"]} if isinstance(tc, dict)
                                   else {"type": "any" if tc == "required" else "auto"})
        if call.stream:
            body["stream"] = True
        body.update(call.extra)
        return self.url(), self.auth(), body

    def broken_body(self, model: str):
        return self.url(), self.auth(), {"model": model, "max_tokens": 16, "messages": "hello"}

    @staticmethod
    def _usage(u: dict | None, res: Result):
        if not u:
            return
        if "input_tokens" in u:
            res.input_tokens = u["input_tokens"]
        if "output_tokens" in u:
            res.output_tokens = u["output_tokens"]
        if "cache_read_input_tokens" in u:
            res.cached_tokens = u["cache_read_input_tokens"]
        if "cache_creation_input_tokens" in u:
            res.cache_write_tokens = u["cache_creation_input_tokens"]
        details = u.get("output_tokens_details") or {}
        if isinstance(details, dict) and details.get("thinking_tokens") is not None:
            res.reasoning_tokens = details["thinking_tokens"]

    def parse(self, obj: dict, res: Result):
        if obj.get("type") == "error":
            res.error = json.dumps(obj.get("error"), ensure_ascii=False)[:500]
            return
        res.model = obj.get("model", "")
        res.request_id = res.request_id or obj.get("id", "")
        for b in obj.get("content") or []:
            if b.get("type") == "text":
                res.text += b.get("text", "")
            elif b.get("type") == "thinking":
                res.reasoning += b.get("thinking", "")
            elif b.get("type") == "tool_use":
                args, raw = parse_args(b.get("input"))
                res.tool_calls.append({"id": b.get("id", ""), "name": b.get("name", ""), "arguments": args, "arguments_raw": raw})
        res.raw_finish = obj.get("stop_reason") or ""
        res.finish_reason = norm_finish(res.raw_finish)
        self._usage(obj.get("usage"), res)
        res.assistant_raw = {"content": obj.get("content") or []}

    def on_event(self, ev, state, res):
        obj = loads(ev)
        t = obj.get("type")
        blocks = state.setdefault("blocks", {})
        if t == "message_start":
            m = obj.get("message") or {}
            res.model = m.get("model", "")
            self._usage(m.get("usage"), res)
        elif t == "content_block_start":
            blocks[obj.get("index", 0)] = {**obj.get("content_block", {}), "_json": ""}
            return obj.get("content_block", {}).get("type") == "tool_use"
        elif t == "content_block_delta":
            d = obj.get("delta") or {}
            b = blocks.setdefault(obj.get("index", 0), {"type": "text", "text": "", "_json": ""})
            if d.get("type") == "text_delta":
                res.text += d.get("text", "")
                b["text"] = b.get("text", "") + d.get("text", "")
                return True
            if d.get("type") == "thinking_delta":
                res.reasoning += d.get("thinking", "")
                return True
            if d.get("type") == "input_json_delta":
                b["_json"] += d.get("partial_json", "")
                return True
        elif t == "message_delta":
            res.raw_finish = (obj.get("delta") or {}).get("stop_reason") or res.raw_finish
            self._usage(obj.get("usage"), res)
        elif t == "error":
            res.error = json.dumps(obj.get("error"), ensure_ascii=False)[:500]
        return False

    def finalize(self, state, res):
        content = []
        for _, b in sorted(state.get("blocks", {}).items()):
            if b.get("type") == "tool_use":
                args, raw = parse_args(b["_json"])
                res.tool_calls.append({"id": b.get("id", ""), "name": b.get("name", ""), "arguments": args, "arguments_raw": raw})
                content.append({"type": "tool_use", "id": b.get("id"), "name": b.get("name"), "input": args or {}})
            elif b.get("type") == "text":
                content.append({"type": "text", "text": b.get("text", "")})
        res.finish_reason = norm_finish(res.raw_finish)
        res.assistant_raw = {"content": content}
