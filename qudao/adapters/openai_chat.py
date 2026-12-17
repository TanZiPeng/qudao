"""OpenAI Chat Completions 协议（官方 / new-api / one-api 等兼容网关 / Azure OpenAI）。"""
from __future__ import annotations

import json

from ..core import Call, Result, content_parts, content_text, norm_finish, parse_args
from .base import Adapter, loads


def user_content(content):
    """字符串保持字符串；含图片时转成 OpenAI 的多模态部件。"""
    if isinstance(content, str):
        return content
    out = []
    for p in content_parts(content):
        if p.get("type") == "text":
            out.append({"type": "text", "text": p.get("text", "")})
        elif p.get("type") == "image":
            out.append({"type": "image_url",
                        "image_url": {"url": f"data:{p.get('media_type', 'image/png')};base64,{p.get('data', '')}"}})
    return out


def _parse_logprobs(lp):
    """统一 OpenAI 的 logprobs 结构为 [{token, logprob, top:[{token, logprob}]}]。"""
    if not isinstance(lp, dict):
        return []
    out = []
    for item in lp.get("content") or []:
        if not isinstance(item, dict):
            continue
        top = [{"token": t.get("token", ""), "logprob": t.get("logprob")}
               for t in (item.get("top_logprobs") or []) if isinstance(t, dict)]
        out.append({"token": item.get("token", ""), "logprob": item.get("logprob"), "top": top})
    return out


class OpenAIChat(Adapter):
    protocol = "openai_chat"

    def url(self, model: str) -> str:
        return self.base_url + self.ch.get("path", "/v1/chat/completions")

    def auth(self) -> dict:
        return {"Authorization": f"Bearer {self.secret()}"}

    def model_field(self, model: str) -> dict:
        return {"model": model}

    def build(self, model: str, call: Call):
        msgs = []
        if call.system:
            msgs.append({"role": self.ch.get("system_role", "system"), "content": call.system})
        for m in call.messages:
            if m["role"] == "assistant":
                am = {"role": "assistant", "content": m.get("content") or None}
                if not isinstance(am["content"], str):
                    am["content"] = content_text(m.get("content")) or None
                if m.get("tool_calls"):
                    am["tool_calls"] = [{"id": t["id"], "type": "function", "function": {
                        "name": t["name"], "arguments": t.get("arguments_raw") or json.dumps(t.get("arguments") or {})}}
                        for t in m["tool_calls"]]
                msgs.append(am)
            elif m["role"] == "tool":
                msgs.append({"role": "tool", "tool_call_id": m["tool_call_id"], "content": m["content"]})
            else:
                msgs.append({"role": m["role"], "content": user_content(m["content"])})
        body = {**self.model_field(model), "messages": msgs}
        if call.max_tokens is not None:
            body[self.ch.get("max_tokens_field", "max_tokens")] = call.max_tokens
        for k in ("temperature", "top_p", "seed"):
            if getattr(call, k) is not None:
                body[k] = getattr(call, k)
        if call.stop:
            body["stop"] = call.stop
        if call.tools:
            body["tools"] = [{"type": "function", "function": {
                "name": t["name"], "description": t.get("description", ""), "parameters": t["parameters"]}}
                for t in call.tools]
        if call.tool_choice:
            tc = call.tool_choice
            body["tool_choice"] = {"type": "function", "function": {"name": tc["name"]}} if isinstance(tc, dict) else tc
        if call.json_schema:
            body["response_format"] = {"type": "json_schema", "json_schema": {
                "name": call.json_schema["name"], "schema": call.json_schema["schema"], "strict": True}}
        if call.logprobs:
            body["logprobs"] = True
            body["top_logprobs"] = 5
        if call.stream:
            body["stream"] = True
            body["stream_options"] = {"include_usage": True}
        body.update(call.extra)
        return self.url(model), self.auth(), body

    def broken_body(self, model: str):
        return self.url(model), self.auth(), {**self.model_field(model), "messages": "hello"}

    @staticmethod
    def _usage(u: dict | None, res: Result):
        if not u:
            return
        res.input_tokens = u.get("prompt_tokens", u.get("input_tokens"))
        res.output_tokens = u.get("completion_tokens", u.get("output_tokens"))
        det = u.get("prompt_tokens_details") or u.get("input_tokens_details") or {}
        res.cached_tokens = det.get("cached_tokens", u.get("cache_read_input_tokens"))
        res.cache_write_tokens = u.get("cache_creation_input_tokens")
        out_det = u.get("completion_tokens_details") or u.get("output_tokens_details") or {}
        res.reasoning_tokens = out_det.get("reasoning_tokens", res.reasoning_tokens)

    def parse(self, obj: dict, res: Result):
        if "error" in obj and not obj.get("choices"):
            res.error = json.dumps(obj["error"], ensure_ascii=False)[:500]
            return
        res.model = obj.get("model", "")
        res.request_id = res.request_id or obj.get("id", "")
        ch = (obj.get("choices") or [{}])[0]
        msg = ch.get("message") or {}
        res.text = msg.get("content") or ""
        res.reasoning = msg.get("reasoning_content") or msg.get("reasoning") or ""
        for t in msg.get("tool_calls") or []:
            fn = t.get("function") or {}
            args, raw = parse_args(fn.get("arguments"))
            res.tool_calls.append({"id": t.get("id", ""), "name": fn.get("name", ""), "arguments": args, "arguments_raw": raw})
        res.raw_finish = ch.get("finish_reason") or ""
        res.finish_reason = norm_finish(res.raw_finish)
        self._usage(obj.get("usage"), res)
        res.logprobs = _parse_logprobs(ch.get("logprobs"))
        res.assistant_raw = msg

    def on_event(self, ev, state, res):
        obj = loads(ev)
        if not obj:
            return False
        if "error" in obj:
            res.error = json.dumps(obj["error"], ensure_ascii=False)[:500]
            return False
        res.model = res.model or obj.get("model", "")
        if obj.get("usage"):
            self._usage(obj["usage"], res)
        content = False
        for ch in obj.get("choices") or []:
            d = ch.get("delta") or {}
            if d.get("content"):
                res.text += d["content"]
                content = True
            r = d.get("reasoning_content") or d.get("reasoning")
            if r:
                res.reasoning += r
                content = True
            for t in d.get("tool_calls") or []:
                slot = state.setdefault("tools", {}).setdefault(t.get("index", 0), {"id": "", "name": "", "args": ""})
                fn = t.get("function") or {}
                slot["id"] = t.get("id") or slot["id"]
                slot["name"] = fn.get("name") or slot["name"]
                slot["args"] += fn.get("arguments") or ""
                content = True
            if ch.get("finish_reason"):
                res.raw_finish = ch["finish_reason"]
        return content

    def finalize(self, state, res):
        for _, s in sorted(state.get("tools", {}).items()):
            args, raw = parse_args(s["args"])
            res.tool_calls.append({"id": s["id"], "name": s["name"], "arguments": args, "arguments_raw": raw})
        res.finish_reason = norm_finish(res.raw_finish)


class AzureOpenAI(OpenAIChat):
    """Azure OpenAI。api_version="v1" 走新版 /openai/v1 路径，否则走 deployments 路径（模型名即部署名）。"""
    protocol = "azure_openai"

    def url(self, model: str) -> str:
        ver = self.ch.get("api_version", "2024-10-21")
        if ver == "v1":
            return f"{self.base_url}/openai/v1/chat/completions"
        return f"{self.base_url}/openai/deployments/{model}/chat/completions?api-version={ver}"

    def auth(self) -> dict:
        return {"api-key": self.secret()}

    def model_field(self, model: str) -> dict:
        return {"model": model} if self.ch.get("api_version") == "v1" else {}
