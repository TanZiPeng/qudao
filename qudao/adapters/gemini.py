"""Google Gemini 原生协议（generateContent / streamGenerateContent?alt=sse）。"""
from __future__ import annotations

import json
import uuid

from ..core import Call, Result, content_parts, content_text, norm_finish, parse_args
from .base import Adapter, loads, merge_roles


def gemini_parts(content) -> list[dict]:
    parts = []
    for p in content_parts(content):
        if p.get("type") == "text":
            parts.append({"text": p.get("text", "")})
        elif p.get("type") == "image":
            parts.append({"inlineData": {"mimeType": p.get("media_type", "image/png"),
                                         "data": p.get("data", "")}})
    return parts


class Gemini(Adapter):
    protocol = "gemini"

    def url(self, model: str, stream: bool) -> str:
        ver = self.ch.get("api_version", "v1beta")
        op = "streamGenerateContent?alt=sse" if stream else "generateContent"
        return f"{self.base_url}/{ver}/models/{model}:{op}"

    def auth(self) -> dict:
        if self.ch.get("auth_bearer"):
            headers = {"Authorization": f"Bearer {self.secret()}"}
            if self.ch.get("both_auth"):
                headers["x-goog-api-key"] = self.secret()
            return headers
        return {"x-goog-api-key": self.secret()}

    @staticmethod
    def convert_messages(messages: list) -> list:
        items = []
        for m in messages:
            if m["role"] == "assistant":
                if isinstance(m.get("raw"), dict) and m["raw"].get("parts"):
                    # 原样回传，保留 thoughtSignature（Gemini 3+ 多轮函数调用必需）
                    items.append({"role": "model", "parts": m["raw"]["parts"]})
                    continue
                parts = [{"text": content_text(m.get("content"))}] if m.get("content") else []
                for t in m.get("tool_calls") or []:
                    parts.append({"functionCall": {"name": t["name"], "args": t.get("arguments") or {}}})
                items.append({"role": "model", "parts": parts})
            elif m["role"] == "tool":
                items.append({"role": "user", "parts": [{"functionResponse": {
                    "name": m["name"], "response": {"result": m["content"]}}}]})
            else:
                items.append({"role": "user", "parts": gemini_parts(m["content"])})
        return merge_roles(items, content_key="parts")

    def build(self, model: str, call: Call):
        body: dict = {"contents": self.convert_messages(call.messages)}
        if call.system:
            body["systemInstruction"] = {"parts": [{"text": call.system}]}
        gc: dict = {}
        if call.max_tokens is not None:
            gc["maxOutputTokens"] = call.max_tokens
        if call.temperature is not None:
            gc["temperature"] = call.temperature
        if call.top_p is not None:
            gc["topP"] = call.top_p
        if call.seed is not None:
            gc["seed"] = call.seed
        if call.stop:
            gc["stopSequences"] = call.stop
        if call.json_schema:
            gc["responseMimeType"] = "application/json"
            gc[self.ch.get("schema_field", "responseJsonSchema")] = call.json_schema["schema"]
        if gc:
            body["generationConfig"] = gc
        if call.tools:
            body["tools"] = [{"functionDeclarations": [
                {"name": t["name"], "description": t.get("description", ""), "parameters": t["parameters"]}
                for t in call.tools]}]
        if call.tool_choice:
            tc = call.tool_choice
            if isinstance(tc, dict):
                fcc = {"mode": "ANY", "allowedFunctionNames": [tc["name"]]}
            else:
                fcc = {"mode": "ANY" if tc == "required" else "AUTO"}
            body["toolConfig"] = {"functionCallingConfig": fcc}
        for k, v in call.extra.items():
            if k == "generationConfig":
                body.setdefault("generationConfig", {}).update(v)
            else:
                body[k] = v
        return self.url(model, call.stream), self.auth(), body

    def broken_body(self, model: str):
        return self.url(model, False), self.auth(), {"contents": "hello"}

    def _chunk(self, obj: dict, res: Result, parts_acc: list | None = None) -> bool:
        if "error" in obj:
            res.error = json.dumps(obj["error"], ensure_ascii=False)[:500]
            return False
        res.model = obj.get("modelVersion", res.model)
        res.request_id = res.request_id or obj.get("responseId", "")
        u = obj.get("usageMetadata")
        if u:
            res.input_tokens = u.get("promptTokenCount", res.input_tokens)
            out = u.get("candidatesTokenCount")
            if out is not None or u.get("thoughtsTokenCount") is not None:
                res.output_tokens = (out or 0) + (u.get("thoughtsTokenCount") or 0)
            if u.get("thoughtsTokenCount") is not None:
                res.reasoning_tokens = u["thoughtsTokenCount"]
            res.cached_tokens = u.get("cachedContentTokenCount", res.cached_tokens)
        content = False
        for cand in (obj.get("candidates") or [])[:1]:
            for p in (cand.get("content") or {}).get("parts") or []:
                if parts_acc is not None:
                    parts_acc.append(p)
                if "functionCall" in p:
                    fc = p["functionCall"]
                    args, raw = parse_args(fc.get("args"))
                    res.tool_calls.append({"id": fc.get("id") or "call_" + uuid.uuid4().hex[:8],
                                           "name": fc.get("name", ""), "arguments": args, "arguments_raw": raw})
                    content = True
                elif "text" in p:
                    if p.get("thought"):
                        res.reasoning += p["text"]
                    else:
                        res.text += p["text"]
                    content = content or bool(p["text"])
            if cand.get("finishReason"):
                res.raw_finish = cand["finishReason"]
        return content

    def parse(self, obj: dict, res: Result):
        parts: list = []
        self._chunk(obj, res, parts)
        self._done(res, parts)

    def on_event(self, ev, state, res):
        return self._chunk(loads(ev), res, state.setdefault("parts", []))

    def finalize(self, state, res):
        self._done(res, state.get("parts", []))

    @staticmethod
    def _done(res: Result, parts: list):
        res.finish_reason = norm_finish(res.raw_finish)
        if res.tool_calls and res.finish_reason == "stop":
            res.finish_reason = "tool_calls"  # Gemini 函数调用时 finishReason 仍为 STOP
        # 流式时相邻文本片段合并，函数调用片段（含签名）原样保留
        merged: list = []
        for p in parts:
            if merged and set(p) == {"text"} and set(merged[-1]) == {"text"}:
                merged[-1] = {"text": merged[-1]["text"] + p["text"]}
            else:
                merged.append(p)
        res.assistant_raw = {"parts": merged}
