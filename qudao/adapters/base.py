"""适配器基类：负责 HTTP、计时、SSE 解析。子类只需实现 build / parse / on_event。"""
from __future__ import annotations

import json
import os
import ssl
import time
import urllib.error
import urllib.parse
import urllib.request

from ..core import Call, Result

USER_AGENT = "qudao-bench/0.1"  # 部分网关会拦截默认的 Python UA
REQUEST_ID_HEADERS = ("x-request-id", "x-amzn-requestid", "request-id", "x-goog-request-id",
                      "apim-request-id", "x-oneapi-request-id", "cf-ray")
_SSL = ssl.create_default_context()


class Adapter:
    protocol = ""
    # 协议能力：探针据此跳过该协议不存在的参数，避免误判渠道丢参
    supports = {"stop": True, "seed": True, "temperature": True, "json_schema": True, "tool_choice": True}

    def __init__(self, channel: dict):
        self.ch = channel
        self.base_url = (channel.get("base_url") or "").rstrip("/")

    # ---- 子类实现 ----
    def build(self, model: str, call: Call) -> tuple[str, dict, dict]:
        raise NotImplementedError

    def parse(self, obj: dict, res: Result) -> None:
        raise NotImplementedError

    def on_event(self, ev, state: dict, res: Result) -> bool:
        """处理一个流式事件；返回 True 表示该事件带有内容（用于 TTFT）。"""
        raise NotImplementedError

    def finalize(self, state: dict, res: Result) -> None:
        pass

    def broken_body(self, model: str) -> tuple[str, dict, dict]:
        """构造一个格式错误的请求体，用于检查网关是否返回 4xx 而不是 5xx。"""
        raise NotImplementedError

    # ---- 公共逻辑 ----
    def secret(self, key: str = "api_key") -> str:
        env = self.ch.get(key + "_env")
        if env:
            return os.environ.get(env, "")
        return self.ch.get(key, "")

    def sign(self, url: str, headers: dict, data: bytes) -> dict:
        return headers

    def opener(self, url: str):
        """代理：channel.proxy 不填用系统代理，"none" 直连，或填代理地址；本机地址始终直连。"""
        proxy = self.ch.get("proxy", "")
        host = urllib.parse.urlsplit(url).hostname or ""
        if proxy == "none" or host in ("127.0.0.1", "localhost", "::1"):
            proxies = {}
        elif proxy:
            proxies = {"http": proxy, "https": proxy}
        else:
            proxies = urllib.request.getproxies()
        return urllib.request.build_opener(urllib.request.ProxyHandler(proxies), urllib.request.HTTPSHandler(context=_SSL))

    def iter_events(self, resp):
        """默认 SSE：逐个产出 data 行的内容。"""
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            payload = line[5:].strip()
            if payload == "[DONE]":
                break
            yield payload

    def invoke(self, model: str, call: Call, timeout: float = 120) -> Result:
        url, headers, body = self.build(model, call)
        return self.send(url, headers, body, call.stream, timeout)

    def request_headers(self, headers: dict) -> dict:
        h = {"Content-Type": "application/json", "User-Agent": USER_AGENT, **headers}
        # 渠道自定义请求头（部分中转需要额外的版本/路由头）；不要在这里写密钥
        h.update({str(k): str(v) for k, v in (self.ch.get("headers") or {}).items()})
        return h

    def send(self, url: str, headers: dict, body, stream: bool, timeout: float) -> Result:
        res = Result()
        data = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        headers = self.request_headers(headers)
        headers = self.sign(url, headers, data)
        t0 = time.perf_counter()
        try:
            req = urllib.request.Request(url, data=data, headers=headers, method="POST")
            try:
                resp = self.opener(url).open(req, timeout=timeout)
            except urllib.error.HTTPError as e:
                resp = e
            res.status = resp.status if hasattr(resp, "status") else resp.code
            res.headers = {k.lower(): v for k, v in resp.headers.items()}
            res.request_id = next((res.headers[h] for h in REQUEST_ID_HEADERS if h in res.headers), "")
            ctype = res.headers.get("content-type", "")
            if res.status >= 400 or not stream or "json" in ctype and "stream" not in ctype:
                raw = resp.read()
                res.first_byte = res.total = time.perf_counter() - t0
                text = raw.decode("utf-8", "replace")
                try:
                    obj = json.loads(text)
                except ValueError:
                    obj = None
                res.raw = obj if obj is not None else text[:2000]
                if res.status >= 400:
                    res.error = f"HTTP {res.status}: {text[:500]}"
                elif obj is None:
                    res.error = f"非 JSON 响应: {text[:300]}"
                else:
                    if stream:
                        res.error = "请求了流式但返回了非流式 JSON"
                    self.parse(obj, res)
            else:
                state: dict = {}
                last = None
                for ev in self.iter_events(resp):
                    now = time.perf_counter() - t0
                    if res.first_byte is None:
                        res.first_byte = now
                    res.chunks += 1
                    _sample_event(res, ev)
                    if self.on_event(ev, state, res):
                        if res.ttft is None:
                            res.ttft = now
                        last = now
                self.finalize(state, res)
                res.total = time.perf_counter() - t0
                if res.ttft is not None and last is not None:
                    res.stream_span = last - res.ttft
            res.ok = res.status < 400 and not res.error
        except Exception as e:  # 网络错误、超时、连接被重置等（状态码记 0）
            res.total = time.perf_counter() - t0
            res.error = f"{type(e).__name__}: {e}"
        return res


def _sample_event(res: Result, ev, head: int = 4, tail: int = 3, limit: int = 1500):
    """保留流式前 head 个和最后 tail 个原始事件，供指纹识别（Azure 首块过滤结果、Bedrock 指标块等）。"""
    if isinstance(ev, tuple):  # Bedrock event-stream: (headers, payload)
        hdr, payload = ev
        payload = payload.decode("utf-8", "replace") if isinstance(payload, bytes) else str(payload)
        text = f'{hdr.get(":event-type", "")} {payload}'
    else:
        text = str(ev)
    text = text[:limit]
    if len(res.raw_events) < head + tail:
        res.raw_events.append(text)
    else:
        res.raw_events[head:] = res.raw_events[head + 1:] + [text]


def loads(payload) -> dict:
    try:
        return json.loads(payload)
    except (TypeError, ValueError):
        return {}


def merge_roles(items: list[dict], role_key: str = "role", content_key: str = "content") -> list[dict]:
    """把相邻同角色消息合并（Anthropic / Gemini / Bedrock 要求角色交替，多个工具结果必须放一条）。"""
    out: list[dict] = []
    for it in items:
        if out and out[-1][role_key] == it[role_key]:
            out[-1][content_key] = out[-1][content_key] + it[content_key]
        else:
            out.append({**it, content_key: list(it[content_key])})
    return out
