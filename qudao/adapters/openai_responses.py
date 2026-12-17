"""OpenAI Responses API（/v1/responses）。

与 Chat Completions 的差异：
  - 输入是 input items（message / function_call / function_call_output），system 走 instructions
  - 上限字段是 max_output_tokens；没有 stop / seed
  - 工具定义是扁平结构；结构化输出走 text.format
  - 结束状态是 status + incomplete_details.reason
多轮回传时原样带回上一轮的 output items（包含 reasoning item 的 id），避免上游拒绝。
"""
from __future__ import annotations

import json
import uuid

from ..core import Call, Result, content_parts, norm_finish, parse_args
from .base import Adapter, loads


def input_content(content) -> list[dict]:
    out = []
    for p in content_parts(content):
        if p.get("type") == "text":
            out.append({"type": "input_text", "text": p.get("text", "")})
        elif p.get("type") == "image":
            out.append({"type": "input_image",
                        "image_url": f"data:{p.get('media_type', 'image/png')};base64,{p.get('data', '')}"})
    return out


class OpenAIResponses(Adapter):
    protocol = "openai_responses"
    supports = {"stop": False, "seed": False, "temperature": True, "json_schema": True, "tool_choice": True}

    def url(self, model: str) -> str:
        return self.base_url + self.ch.get("path", "/v1/responses")

    def auth(self) -> dict:
        return {"Authorization": f"Bearer {self.secret()}"}

    def build(self, model: str, call: Call):
        items: list[dict] = []
        for m in call.messages:
            if m["role"] == "assistant":
                raw = m.get("raw")
                if isinstance(raw, dict) and raw.get("items"):
                    items.extend(raw["items"])
                    continue
                if m.get("content"):
                    items.append({"role": "assistant",
                                  "content": [{"type": "output_text", "text": m["content"]}]})
                for t in m.get("tool_calls") or []:
                    items.append({"type": "function_call", "call_id": t.get("id") or "call_" + uuid.uuid4().hex[:8],
                                  "name": t.get("name", ""),
                                  "arguments": t.get("arguments_raw") or json.dumps(t.get("arguments") or {})})
            elif m["role"] == "tool":
                items.append({"type": "function_call_output", "call_id": m.get("tool_call_id", ""),
                              "output": m.get("content") or ""})
            else:
                items.append({"role": m["role"], "content": input_content(m["content"])})

        body: dict = {"model": model, "input": items}
        if call.system:
            body["instructions"] = call.system
        if call.max_tokens is not None:
            body["max_output_tokens"] = call.max_tokens
        for k in ("temperature", "top_p"):
            if getattr(call, k) is not None:
                body[k] = getattr(call, k)
        if call.tools:
            body["tools"] = [{"type": "function", "name": t["name"], "description": t.get("description", ""),
                              "parameters": t["parameters"]} for t in call.tools]
        if call.tool_choice:
            tc = call.tool_choice
            body["tool_choice"] = ({"type": "function", "name": tc["name"]} if isinstance(tc, dict) else tc)
        if call.json_schema:
            body["text"] = {"format": {"type": "json_schema", "name": call.json_schema["name"],
                                       "schema": call.json_schema["schema"], "strict": True}}
        if call.stream:
            body["stream"] = True
        body.update(call.extra)
        return self.url(model), self.auth(), body

    def broken_body(self, model: str):
        return self.url(model), self.auth(), {"model": model, "input": 123}

    @staticmethod
    def _usage(u: dict | None, res: Result):
        if not u:
            return
        res.input_tokens = u.get("input_tokens", res.input_tokens)
        res.output_tokens = u.get("output_tokens", res.output_tokens)
        inp = u.get("input_tokens_details") or {}
        out = u.get("output_tokens_details") or {}
        res.cached_tokens = inp.get("cached_tokens", res.cached_tokens)
        res.reasoning_tokens = out.get("reasoning_tokens", res.reasoning_tokens)

    @staticmethod
    def _finish(obj: dict, has_tools: bool) -> tuple[str, str]:
        status = obj.get("status") or ""
        reason = (obj.get("incomplete_details") or {}).get("reason") or ""
        if reason:
            return norm_finish(reason), reason
        if status == "completed":
            return "tool_calls" if has_tools else "stop", status
        if status == "failed":
            return "other", status
        return norm_finish(status), status

    def parse(self, obj: dict, res: Result):
        if "error" in obj and not obj.get("output"):
            res.error = json.dumps(obj["error"], ensure_ascii=False)[:500]
            return
        res.model = obj.get("model", "")
        res.request_id = res.request_id or obj.get("id", "")
        items = obj.get("output") or []
        for it in items:
            kind = it.get("type")
            if kind == "message":
                for c in it.get("content") or []:
                    if c.get("type") == "output_text":
                        res.text += c.get("text", "")
                    elif c.get("type") == "refusal":
                        res.text += c.get("refusal", "")
            elif kind == "reasoning":
                for c in (it.get("summary") or []) + (it.get("content") or []):
                    res.reasoning += c.get("text", "")
            elif kind == "function_call":
                args, raw = parse_args(it.get("arguments"))
                res.tool_calls.append({"id": it.get("call_id") or it.get("id", ""), "name": it.get("name", ""),
                                       "arguments": args, "arguments_raw": raw})
        res.finish_reason, res.raw_finish = self._finish(obj, bool(res.tool_calls))
        self._usage(obj.get("usage"), res)
        res.assistant_raw = {"items": items}

    def on_event(self, ev, state, res):
        obj = loads(ev)
        t = obj.get("type") or ""
        items = state.setdefault("items", {})
        if t == "response.created":
            res.model = (obj.get("response") or {}).get("model", res.model)
            return False
        if t in ("response.output_item.added", "response.output_item.done"):
            it = obj.get("item") or {}
            iid = it.get("id") or f"item{len(items)}"
            items[iid] = {**items.get(iid, {}), **it}
            if (it.get("type") == "function_call"
                    and not any(c["id"] in (it.get("call_id"), iid) for c in res.tool_calls)):
                res.tool_calls.append({"id": it.get("call_id") or iid, "name": it.get("name", ""),
                                       "arguments": None, "arguments_raw": it.get("arguments") or ""})
            return False
        if t == "response.function_call_arguments.delta":
            iid = obj.get("item_id") or ""
            it = items.setdefault(iid, {"type": "function_call", "id": iid, "name": "", "arguments": ""})
            it["arguments"] = (it.get("arguments") or "") + obj.get("delta", "")
            for c in res.tool_calls:
                if c["id"] == it.get("call_id") or c["id"] == iid:
                    c["arguments_raw"] = it["arguments"]
                    break
            return False
        if t == "response.output_text.delta":
            res.text += obj.get("delta", "")
            return bool(obj.get("delta"))
        if t in ("response.reasoning_text.delta", "response.reasoning_summary_text.delta"):
            res.reasoning += obj.get("delta", "")
            return bool(obj.get("delta"))
        if t in ("response.completed", "response.incomplete"):
            r = obj.get("response") or {}
            res.model = r.get("model", res.model)
            res.request_id = res.request_id or r.get("id", "")
            self._usage(r.get("usage"), res)
            res.finish_reason, res.raw_finish = self._finish(r, bool(res.tool_calls))
            state["output"] = r.get("output") or []
            return False
        if t == "error":
            res.error = (obj.get("message") or json.dumps(obj.get("error") or obj, ensure_ascii=False))[:500]
        return False

    def finalize(self, state, res):
        # 用累积到的完整 function_call 参数覆盖流式增量
        by_id = state.get("items", {})
        final = []
        for c in res.tool_calls:
            item = next((it for it in by_id.values() if it.get("type") == "function_call"
                         and (it.get("call_id") == c["id"] or it.get("id") == c["id"])), None)
            raw = (item or {}).get("arguments") or c.get("arguments_raw") or ""
            c["arguments"], c["arguments_raw"] = parse_args(raw)
            if item and item.get("name"):
                c["name"] = item["name"]
            final.append({"type": "function_call", "id": (item or {}).get("id") or c["id"],
                          "call_id": c["id"], "name": c["name"], "arguments": raw})
        if not res.finish_reason:
            res.finish_reason, res.raw_finish = self._finish({}, bool(final))
        assistant = list(final)
        if res.text:
            assistant.insert(0, {"role": "assistant", "content": [{"type": "output_text", "text": res.text}]})
        res.assistant_raw = {"items": assistant}
