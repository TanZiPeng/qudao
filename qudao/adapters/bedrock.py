"""AWS Bedrock Converse / ConverseStream。

鉴权两种:
  auth="bearer"  Bedrock API Key（ABSK... 或 bedrock-api-key-...），走 Authorization: Bearer
  auth="sigv4"   AK/SK（可选 session token），标准库实现 SigV4 签名
流式响应是 AWS event-stream 二进制帧，这里自带解码。
"""
from __future__ import annotations

import datetime
import hashlib
import hmac
import json
import struct
import urllib.parse

from ..core import Call, Result, content_parts, content_text, norm_finish, parse_args
from .base import Adapter, merge_roles


def bedrock_blocks(content) -> list[dict]:
    blocks = []
    for p in content_parts(content):
        if p.get("type") == "text":
            blocks.append({"text": p.get("text", "")})
        elif p.get("type") == "image":
            fmt = p.get("media_type", "image/png").rsplit("/", 1)[-1]
            blocks.append({"image": {"format": "jpeg" if fmt == "jpg" else fmt,
                                     "source": {"bytes": p.get("data", "")}}})
    return blocks


class Bedrock(Adapter):
    protocol = "bedrock"

    def __init__(self, channel: dict):
        super().__init__(channel)
        self.region = channel.get("region", "us-east-1")
        if not self.base_url:
            self.base_url = f"https://bedrock-runtime.{self.region}.amazonaws.com"

    def url(self, model: str, stream: bool) -> str:
        return f"{self.base_url}/model/{urllib.parse.quote(model, safe='')}/{'converse-stream' if stream else 'converse'}"

    def auth(self) -> dict:
        if self.ch.get("auth", "bearer") == "bearer":
            return {"Authorization": f"Bearer {self.secret()}"}
        return {}

    def sign(self, url, headers, data):
        if self.ch.get("auth", "bearer") != "sigv4":
            return headers
        return sigv4(url, headers, data, self.secret("access_key"), self.secret("secret_key"),
                     self.secret("session_token"), self.region)

    @staticmethod
    def convert_messages(messages: list) -> list:
        items = []
        for m in messages:
            if m["role"] == "assistant":
                if isinstance(m.get("raw"), dict) and m["raw"].get("content"):
                    items.append({"role": "assistant", "content": m["raw"]["content"]})
                    continue
                blocks = [{"text": content_text(m.get("content"))}] if m.get("content") else []
                for t in m.get("tool_calls") or []:
                    blocks.append({"toolUse": {"toolUseId": t["id"], "name": t["name"], "input": t.get("arguments") or {}}})
                items.append({"role": "assistant", "content": blocks})
            elif m["role"] == "tool":
                items.append({"role": "user", "content": [{"toolResult": {
                    "toolUseId": m["tool_call_id"], "content": [{"text": m["content"]}]}}]})
            else:
                items.append({"role": "user", "content": bedrock_blocks(m["content"])})
        return merge_roles(items)

    def build(self, model: str, call: Call):
        body: dict = {"messages": self.convert_messages(call.messages)}
        if call.system:
            body["system"] = [{"text": call.system}]
            if call.cache_system:
                body["system"].append({"cachePoint": {"type": "default"}})
        ic: dict = {}
        if call.max_tokens is not None:
            ic["maxTokens"] = call.max_tokens
        if call.temperature is not None:
            ic["temperature"] = call.temperature
        if call.top_p is not None:
            ic["topP"] = call.top_p
        if call.stop:
            ic["stopSequences"] = call.stop
        if ic:
            body["inferenceConfig"] = ic
        if call.tools:
            tcfg: dict = {"tools": [{"toolSpec": {"name": t["name"], "description": t.get("description", "") or t["name"],
                                                  "inputSchema": {"json": t["parameters"]}}} for t in call.tools]}
            tc = call.tool_choice
            if isinstance(tc, dict):
                tcfg["toolChoice"] = {"tool": {"name": tc["name"]}}
            elif tc == "required":
                tcfg["toolChoice"] = {"any": {}}
            elif tc == "auto":
                tcfg["toolChoice"] = {"auto": {}}
            body["toolConfig"] = tcfg
        body.update(call.extra)
        return self.url(model, call.stream), self.auth(), body

    def broken_body(self, model: str):
        return self.url(model, False), self.auth(), {"messages": "hello"}

    @staticmethod
    def _usage(u: dict | None, res: Result):
        if not u:
            return
        res.input_tokens = u.get("inputTokens", res.input_tokens)
        res.output_tokens = u.get("outputTokens", res.output_tokens)
        res.cached_tokens = u.get("cacheReadInputTokens", res.cached_tokens)
        res.cache_write_tokens = u.get("cacheWriteInputTokens", res.cache_write_tokens)

    def parse(self, obj: dict, res: Result):
        if "message" in obj and "output" not in obj:  # 错误体 {"message": "..."}
            res.error = obj["message"][:500]
            return
        msg = (obj.get("output") or {}).get("message") or {}
        for b in msg.get("content") or []:
            if "text" in b:
                res.text += b["text"]
            elif "reasoningContent" in b:
                res.reasoning += ((b["reasoningContent"].get("reasoningText") or {}).get("text") or "")
            elif "toolUse" in b:
                tu = b["toolUse"]
                args, raw = parse_args(tu.get("input"))
                res.tool_calls.append({"id": tu.get("toolUseId", ""), "name": tu.get("name", ""), "arguments": args, "arguments_raw": raw})
        res.raw_finish = obj.get("stopReason", "")
        res.finish_reason = norm_finish(res.raw_finish)
        self._usage(obj.get("usage"), res)
        res.assistant_raw = {"content": msg.get("content") or []}

    def iter_events(self, resp):
        buf = b""
        reader = resp.read1 if hasattr(resp, "read1") else resp.read
        while True:
            chunk = reader(65536)
            if not chunk:
                break
            buf += chunk
            while len(buf) >= 12:
                total, hlen = struct.unpack(">II", buf[:8])
                if len(buf) < total:
                    break
                msg, buf = buf[:total], buf[total:]
                yield _es_headers(msg[12:12 + hlen]), msg[12 + hlen:total - 4]

    def on_event(self, ev, state, res):
        headers, payload = ev
        try:
            obj = json.loads(payload or b"{}")
        except ValueError:
            obj = {}
        if headers.get(":message-type") == "exception":
            res.error = f"{headers.get(':exception-type')}: {obj.get('message', '')}"[:500]
            return False
        et = headers.get(":event-type")
        blocks = state.setdefault("blocks", {})
        idx = obj.get("contentBlockIndex", 0)
        if et == "contentBlockStart":
            tu = (obj.get("start") or {}).get("toolUse")
            if tu:
                blocks[idx] = {"tool": tu, "json": ""}
                return True
        elif et == "contentBlockDelta":
            d = obj.get("delta") or {}
            if "text" in d:
                res.text += d["text"]
                b = blocks.setdefault(idx, {"text": ""})
                b["text"] = b.get("text", "") + d["text"]
                return True
            if "toolUse" in d:
                blocks.setdefault(idx, {"tool": {}, "json": ""})["json"] += d["toolUse"].get("input", "")
                return True
            if "reasoningContent" in d:
                res.reasoning += d["reasoningContent"].get("text", "")
                return True
        elif et == "messageStop":
            res.raw_finish = obj.get("stopReason", "")
        elif et == "metadata":
            self._usage(obj.get("usage"), res)
        return False

    def finalize(self, state, res):
        content = []
        for _, b in sorted(state.get("blocks", {}).items()):
            if "tool" in b:
                args, raw = parse_args(b["json"])
                tid, name = b["tool"].get("toolUseId", ""), b["tool"].get("name", "")
                res.tool_calls.append({"id": tid, "name": name, "arguments": args, "arguments_raw": raw})
                content.append({"toolUse": {"toolUseId": tid, "name": name, "input": args or {}}})
            elif b.get("text"):
                content.append({"text": b["text"]})
        res.finish_reason = norm_finish(res.raw_finish)
        res.assistant_raw = {"content": content}


def _es_headers(b: bytes) -> dict:
    out, i = {}, 0
    sizes = {2: 1, 3: 2, 4: 4, 5: 8, 8: 8, 9: 16}
    while i < len(b):
        n = b[i]
        name = b[i + 1:i + 1 + n].decode()
        i += 1 + n
        t = b[i]
        i += 1
        if t in (0, 1):
            out[name] = t == 0
        elif t in (6, 7):
            ln = struct.unpack(">H", b[i:i + 2])[0]
            raw = b[i + 2:i + 2 + ln]
            out[name] = raw.decode() if t == 7 else raw
            i += 2 + ln
        else:
            i += sizes.get(t, 0)
    return out


def sigv4(url: str, headers: dict, body: bytes, ak: str, sk: str, token: str, region: str,
          service: str = "bedrock", method: str = "POST") -> dict:
    u = urllib.parse.urlsplit(url)
    now = datetime.datetime.now(datetime.timezone.utc)
    amz_date, date = now.strftime("%Y%m%dT%H%M%SZ"), now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(body).hexdigest()
    h = {k.lower(): str(v) for k, v in headers.items()}
    h.update({"host": u.netloc, "x-amz-date": amz_date, "x-amz-content-sha256": payload_hash})
    if token:
        h["x-amz-security-token"] = token
    signed = sorted(k for k in h if k in ("host", "content-type") or k.startswith("x-amz-"))
    query = "&".join(sorted(u.query.split("&"))) if u.query else ""
    canonical = "\n".join([
        method.upper(), urllib.parse.quote(u.path, safe="/~"), query,
        "".join(f"{k}:{h[k].strip()}\n" for k in signed), ";".join(signed), payload_hash])
    scope = f"{date}/{region}/{service}/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])

    def _h(key, msg):
        return hmac.new(key, msg.encode(), hashlib.sha256).digest()

    k = _h(_h(_h(_h(("AWS4" + sk).encode(), date), region), service), "aws4_request")
    sig = hmac.new(k, to_sign.encode(), hashlib.sha256).hexdigest()
    h["authorization"] = f"AWS4-HMAC-SHA256 Credential={ak}/{scope}, SignedHeaders={';'.join(signed)}, Signature={sig}"
    h.pop("host")
    return h
