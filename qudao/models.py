"""直连探测：根据 URL + Key 自动识别协议、获取上游模型列表，并给出可用的适配器配置。

只发 GET /models 一类的读请求，不会触发对话；超时短，失败会保留每次尝试的状态码。
"""
from __future__ import annotations

import json
import ssl
import urllib.error
import urllib.parse
import urllib.request
from collections import Counter
from urllib.parse import urlsplit

from . import providers
from .adapters.base import USER_AGENT
from .adapters.bedrock import sigv4

MODEL_SUFFIXES = ("/v1beta/models", "/v1/chat/completions", "/v1/responses", "/v1/messages",
                  "/chat/completions", "/v1/models", "/responses", "/models")
OFFICIAL_PROTOCOLS = ("openai_chat", "openai_responses", "anthropic", "gemini", "azure_openai", "bedrock")
_SSL = ssl.create_default_context()


class _SameHostRedirect(urllib.request.HTTPRedirectHandler):
    """禁止把带密钥的请求重定向到其他域名。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        a, b = urlsplit(req.full_url), urlsplit(newurl)
        if (a.scheme, a.netloc) != (b.scheme, b.netloc):
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _split_base(base_url: str) -> tuple[str, str, str]:
    u = urlsplit((base_url or "").strip())
    if u.scheme not in ("http", "https") or not u.netloc:
        raise ValueError("地址必须是 http:// 或 https:// 开头的完整 URL")
    path = u.path.rstrip("/")
    for suffix in MODEL_SUFFIXES:
        if path.endswith(suffix):
            if suffix.startswith("/v1/"):
                path = path[:-len(suffix)] + "/v1"
            elif suffix.startswith("/v1beta/"):
                path = path[:-len(suffix)] + "/v1beta"
            else:
                path = path[:-len(suffix)]
            path = path.rstrip("/")
            break
    return u.scheme, u.netloc, path


def normalize_base(base_url: str) -> str:
    scheme, netloc, path = _split_base(base_url)
    return f"{scheme}://{netloc}{path}"


def _join(root: str, suffix: str) -> str:
    return root.rstrip("/") + suffix


def candidate_models_urls(spec: dict, protocol: str) -> list[str]:
    """为某协议生成模型列表候选地址（保留用户自定义路径前缀）。"""
    scheme, netloc, path = _split_base(spec.get("base_url", ""))
    origin = f"{scheme}://{netloc}"
    root = origin + path
    urls: list[str] = []
    if protocol in ("openai_chat", "openai_responses"):
        if path.endswith("/v1"):
            urls = [_join(root, "/models")]
        else:
            urls = [_join(root, "/v1/models"), _join(root, "/models")]
    elif protocol == "anthropic":
        if path.endswith("/v1"):
            urls = [_join(root, "/models")]
        else:
            urls = [_join(root, "/v1/models"), _join(root, "/models")]
    elif protocol == "gemini":
        if path.endswith("/v1beta") or path.endswith("/v1"):
            urls = [_join(root, "/models")]
        else:
            urls = [_join(root, "/v1beta/models"), _join(root, "/v1/models")]
    elif protocol == "azure_openai":
        ver = spec.get("api_version") or "2024-10-21"
        q = urllib.parse.urlencode({"api-version": ver})
        urls = [f"{origin}/openai/deployments?{q}", f"{origin}/openai/models?{q}"]
    elif protocol == "bedrock":
        region = spec.get("region") or "us-east-1"
        host = urlsplit(spec.get("base_url") or "").hostname or ""
        if host.startswith("bedrock") and host.endswith(".amazonaws.com"):
            urls = [f"https://{host}/foundation-models"]
        else:
            urls = [f"https://bedrock.{region}.amazonaws.com/foundation-models"]
    out = []
    original = (spec.get("base_url") or "").strip().rstrip("/")
    if original.endswith("/models"):
        out.append(original)
    for u in urls:
        if u not in out:
            out.append(u)
    return out


def _headers(spec: dict, protocol: str) -> dict:
    custom = {str(k): str(v) for k, v in (spec.get("headers") or {}).items()}
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json", **custom}
    key = spec.get("api_key") or ""
    if protocol in ("openai_chat", "openai_responses"):
        if key:
            headers.setdefault("Authorization", f"Bearer {key}")
    elif protocol == "anthropic":
        if key:
            headers.setdefault("x-api-key", key)
        headers.setdefault("anthropic-version", spec.get("api_version") or "2023-06-01")
    elif protocol == "gemini":
        if key:
            headers.setdefault("x-goog-api-key", key)
    elif protocol == "azure_openai":
        if key:
            headers.setdefault("api-key", key)
    elif protocol == "bedrock":
        if key and not (spec.get("access_key") and spec.get("secret_key")):
            headers.setdefault("Authorization", f"Bearer {key}")
    return headers


def _opener(url: str, proxy: str):
    host = urlsplit(url).hostname or ""
    if proxy == "none" or host in ("127.0.0.1", "localhost", "::1"):
        proxies = {}
    elif proxy:
        proxies = {"http": proxy, "https": proxy}
    else:
        proxies = urllib.request.getproxies()
    return urllib.request.build_opener(
        urllib.request.ProxyHandler(proxies),
        urllib.request.HTTPSHandler(context=_SSL),
        _SameHostRedirect(),
    )


def _safe_headers(headers) -> dict:
    out = {}
    for k, v in (headers or {}).items():
        low = str(k).lower()
        if low in ("set-cookie", "content-length", "transfer-encoding", "connection", "keep-alive",
                   "date", "content-encoding", "strict-transport-security", "content-security-policy"):
            continue
        out[low] = str(v)[:200]
    return dict(list(out.items())[:30])


def _scrub(text: str, spec: dict) -> str:
    for key in ("api_key", "access_key", "secret_key", "session_token"):
        val = spec.get(key)
        if val:
            text = text.replace(str(val), "***")
    return text


def _fetch(url: str, headers: dict, timeout: float, proxy: str, protocol: str, spec: dict) -> dict:
    headers = dict(headers)
    if protocol == "bedrock" and spec.get("access_key") and spec.get("secret_key"):
        headers = sigv4(url, headers, b"", spec["access_key"], spec["secret_key"],
                        spec.get("session_token", ""), spec.get("region") or "us-east-1",
                        service="bedrock", method="GET")
    req = urllib.request.Request(url, headers=headers, method="GET")
    try:
        resp = _opener(url, proxy).open(req, timeout=timeout)
    except urllib.error.HTTPError as e:
        raw = e.read(400_000)
        e.close()
        text = raw.decode("utf-8", "replace")
        return {"status": e.code, "headers": _safe_headers(e.headers), "text": _scrub(text, spec),
                "obj": _json(text), "error": _scrub(_error_text(text, e.code), spec)}
    except Exception as e:
        return {"status": 0, "headers": {}, "text": "", "obj": None,
                "error": f"{type(e).__name__}: {e}"}
    raw = resp.read(600_000)
    text = raw.decode("utf-8", "replace")
    return {"status": getattr(resp, "status", 200), "headers": _safe_headers(resp.headers),
            "text": _scrub(text, spec), "obj": _json(text), "error": ""}


def _json(text: str):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


def _error_text(text: str, status: int) -> str:
    obj = _json(text)
    if isinstance(obj, dict):
        err = obj.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])[:300]
        if isinstance(err, str):
            return err[:300]
        if obj.get("message"):
            return str(obj["message"])[:300]
    return (text or f"HTTP {status}")[:300]


def parse_models(protocol: str, obj) -> list[dict]:
    if isinstance(obj, list):
        items = obj
    elif isinstance(obj, dict):
        items = (obj.get("data") or obj.get("models") or obj.get("value") or obj.get("modelSummaries") or [])
    else:
        return []
    out, seen = [], set()
    for it in items:
        if not isinstance(it, dict):
            continue
        mid = it.get("id") or it.get("name") or it.get("modelId") or ""
        if protocol == "gemini" and str(mid).startswith("models/"):
            mid = str(mid)[len("models/"):]
        if protocol == "azure_openai":
            props = it.get("properties") or {}
            model = props.get("model") or {}
            mid = it.get("name") or mid
            owned = model.get("publisher") or ""
            display = model.get("name") or it.get("displayName") or mid
            provider_name = owned
        else:
            owned = it.get("owned_by") or it.get("publisher") or ""
            display = it.get("display_name") or it.get("displayName") or mid
            provider_name = it.get("providerName") or it.get("provider_name") or ""
        mid = str(mid).strip()
        if not mid or mid in seen:
            continue
        seen.add(mid)
        out.append({
            "id": mid, "owned_by": str(owned), "provider_name": str(provider_name),
            "display_name": str(display), "created": it.get("created") or it.get("created_at"),
            "raw_type": it.get("object") or it.get("type"),
        })
    return out


def _adapter_channel(protocol: str, models_url: str, spec: dict) -> dict:
    u = urlsplit(models_url)
    origin = f"{u.scheme}://{u.netloc}"
    path = u.path.rstrip("/")

    def base_before(suffix: str) -> str:
        return models_url[:-len(suffix)].rstrip("/") if models_url.endswith(suffix) else origin

    ch: dict = {"protocol": protocol, "base_url": origin}
    if protocol in ("openai_chat", "openai_responses"):
        base = base_before("/models")
        ch["base_url"] = base
        if base.endswith("/v1"):
            ch["path"] = "/chat/completions" if protocol == "openai_chat" else "/responses"
        else:
            ch["path"] = "/v1/chat/completions" if protocol == "openai_chat" else "/v1/responses"
    elif protocol == "anthropic":
        base = base_before("/models")
        ch["base_url"] = base
        ch["path"] = "/messages" if base.endswith("/v1") else "/v1/messages"
    elif protocol == "gemini":
        if models_url.endswith("/v1beta/models"):
            ch["base_url"] = models_url[:-len("/v1beta/models")]
            ch["api_version"] = "v1beta"
        elif models_url.endswith("/v1/models"):
            ch["base_url"] = models_url[:-len("/v1/models")]
            ch["api_version"] = "v1"
        else:
            ch["base_url"] = base_before("/models")
            ch["api_version"] = "v1beta"
    elif protocol == "azure_openai":
        ch["base_url"] = origin
        ch["api_version"] = spec.get("api_version") or "2024-10-21"
    elif protocol == "bedrock":
        region = spec.get("region") or "us-east-1"
        ch["region"] = region
        ch["base_url"] = f"https://bedrock-runtime.{region}.amazonaws.com"
        if spec.get("auth"):
            ch["auth"] = spec["auth"]
    for k in ("path", "api_version", "region"):
        if spec.get(k) and k not in ch:
            ch[k] = spec[k]
    return ch


def detect(spec: dict) -> dict:
    """尝试识别协议并获取模型列表。返回 connection 所需信息，不含请求头/密钥。"""
    if not (spec.get("base_url") or "").strip():
        raise ValueError("请填写上游地址")
    timeout = float(spec.get("timeout") or 8)
    proxy = spec.get("proxy") or ""
    selected = (spec.get("protocol") or "auto").strip()
    host = urlsplit(spec.get("base_url", "")).hostname or ""
    if not spec.get("region") and host.startswith("bedrock-runtime."):
        parts = host.split(".")
        if len(parts) >= 2:
            spec["region"] = parts[1]
    protocols = [selected] if selected != "auto" else ["openai_chat", "anthropic", "gemini"]
    if selected == "auto":
        if (spec.get("api_version") or host.endswith(".openai.azure.com")
                or host.endswith(".cognitiveservices.azure.com")):
            protocols.append("azure_openai")
        if spec.get("region") and (spec.get("access_key") or spec.get("api_key")):
            protocols.append("bedrock")
    attempts, best = [], None
    tried = set()
    for protocol in protocols:
        if protocol not in OFFICIAL_PROTOCOLS:
            attempts.append({"protocol": protocol, "url": "", "status": 0, "count": 0,
                             "error": f"未知协议 {protocol}"})
            continue
        for url in candidate_models_urls(spec, protocol):
            if (protocol, url) in tried:
                continue
            tried.add((protocol, url))
            r = _fetch(url, _headers(spec, protocol), timeout, proxy, protocol, spec)
            models = parse_models(protocol, r["obj"]) if r["status"] == 200 else []
            attempts.append({"protocol": protocol, "url": url, "status": r["status"],
                             "count": len(models), "error": r["error"][:300],
                             "headers": r["headers"]})
            if r["status"] == 200 and models:
                best = {"protocol": protocol, "url": url, "headers": r["headers"], "models": models,
                        "obj": r["obj"]}
                break
            if r["status"] == 200 and best is None:
                best = {"protocol": protocol, "url": url, "headers": r["headers"], "models": [],
                        "obj": r["obj"]}
        if best and best["models"]:
            break

    if best:
        protocol = best["protocol"]
        models = best["models"]
        channel = _adapter_channel(protocol, best["url"], spec)
        analysis = providers.analyze_models(models, best["headers"], channel["base_url"])
    else:
        protocol = selected if selected != "auto" else "openai_chat"
        try:
            fallback = normalize_base(spec.get("base_url", "")) + "/models"
            channel = _adapter_channel(protocol, fallback, spec)
        except ValueError:
            channel = {"protocol": protocol, "base_url": spec.get("base_url", "")}
        models = []
        analysis = providers.analyze_models([], {}, channel.get("base_url", ""))
    return {
        "ok": bool(models), "protocol": protocol, "channel": channel,
        "models": models, "analysis": analysis, "attempts": attempts,
        "error": "" if models else _best_error(attempts),
        "model_url": best["url"] if best else "",
        "headers": best["headers"] if best else {},
    }


def _best_error(attempts: list[dict]) -> str:
    statuses = Counter(str(a.get("status")) for a in attempts if a.get("status"))
    errors = [a["error"] for a in attempts if a.get("error")]
    prefix = f"尝试 {len(attempts)} 个地址均未拿到模型列表"
    if statuses:
        prefix += "（状态码 " + ", ".join(f"{k}×{v}" for k, v in statuses.most_common()) + "）"
    return prefix + ("：" + errors[0] if errors else "")
