"""上游归属识别：根据域名、响应头、响应体、模型元数据判断服务商与模型厂商。

这不是指纹库层面的"证明"，而是证据打分。输出平台、厂商、官方/中转/疑似逆向、置信度和证据，
并在模型清单或多次测试之间汇总，识别"混合资源"。
"""
from __future__ import annotations

import json
import re
from collections import Counter
from urllib.parse import urlsplit

PLATFORM_LABELS = {
    "openai": "OpenAI",
    "azure": "Azure OpenAI",
    "anthropic": "Anthropic",
    "google-gemini": "Google Gemini (AI Studio)",
    "google-vertex": "Google Vertex AI",
    "aws-bedrock": "AWS Bedrock",
    "ccmax": "CCMax 渠道（特征匹配）",
    "kiro": "Kiro 逆向",
    "antigravity": "Antigravity 逆向",
    "gemini-cli": "Gemini CLI 逆向",
    "relay": "第三方中转/聚合",
    "reverse": "疑似逆向/网页转 API",
    "unknown": "无法确定",
}
VENDOR_LABELS = {
    "openai": "OpenAI", "anthropic": "Anthropic", "google": "Google", "meta": "Meta",
    "deepseek": "DeepSeek", "alibaba": "阿里云 Qwen", "zhipu": "智谱 GLM", "moonshot": "月之暗面",
    "xai": "xAI", "mistral": "Mistral", "cohere": "Cohere", "amazon": "Amazon", "ai21": "AI21",
    "baidu": "百度文心", "bytedance": "字节豆包", "tencent": "腾讯混元", "iflytek": "讯飞星火",
    "stepfun": "阶跃星辰", "minimax": "MiniMax", "01ai": "零一万物", "microsoft": "Microsoft",
    "nvidia": "NVIDIA", "perplexity": "Perplexity", "stability": "Stability AI", "writer": "Writer",
    "luma": "Luma AI", "twelvelabs": "TwelveLabs", "unknown": "未知",
}

OFFICIAL_PLATFORMS = {"openai", "azure", "anthropic", "google-gemini", "google-vertex", "aws-bedrock"}

# 中转实现 / 渠道名关键字（出现在域名、请求头、错误体里时作为证据）
RELAY_KEYWORDS = {
    "ccmax": ("ccmax", "cc-max", "cc_max"),
    "new-api": ("new-api", "newapi", "x-new-api", "one-api", "oneapi", "x-oneapi", "one_api"),
    "aigatehub": ("aigatehub", "aigate"),
    "openwebui": ("open-webui", "openwebui"),
    "lobechat": ("lobechat", "lobe-chat"),
    "fastgpt": ("fastgpt",),
    "dify": ("dify",),
}

REVERSE_SIGNS = (
    "cf_clearance", "oai-did", "oai-client-version", "chatgpt.com", "chat.openai.com",
    "claude.ai", "__secure-next-auth", "csrf_token", "x-oai-device-id",
)

# 模型名前缀 → 厂商。顺序重要（更具体的在前）。
MODEL_PREFIXES = (
    (r"^(anthropic|amazon|meta|mistral|cohere|ai21|deepseek|stability|writer|luma|twelvelabs)\.",
     None),  # Bedrock 复合 ID，交给 _bedrock_vendor
    (r"^(us|eu|apac|us-gov|global)\.", None),
    (r"^(gpt|chatgpt|davinci|babbage|text-embedding|text-davinci|whisper|tts|dall-e|sora|gpt-image|o[1-9])",
     "openai"),
    (r"^claude", "anthropic"),
    (r"^(gemini|gemma|palm|text-bison|imagen|veo|learnlm)", "google"),
    (r"^deepseek", "deepseek"),
    (r"^(qwen|qwq|qwen2|qwen3)", "alibaba"),
    (r"^(glm|chatglm|cogview|cogvideo)", "zhipu"),
    (r"^(moonshot|kimi)", "moonshot"),
    (r"^grok", "xai"),
    (r"^(llama|meta-llama)", "meta"),
    (r"^(mistral|mixtral|codestral|pixtral|devstral)", "mistral"),
    (r"^(command|embed-english|embed-multilingual|rerank)", "cohere"),
    (r"^(amazon\.(titan|nova)|titan|nova-)", "amazon"),
    (r"^(ai21\.|jamba)", "ai21"),
    (r"^ernie", "baidu"),
    (r"^(doubao|skylark|seed-|ep-)", "bytedance"),
    (r"^hunyuan", "tencent"),
    (r"^spark", "iflytek"),
    (r"^step-", "stepfun"),
    (r"^(abab|minimax)", "minimax"),
    (r"^yi-", "01ai"),
    (r"^phi", "microsoft"),
    (r"^nemotron", "nvidia"),
    (r"^sonar", "perplexity"),
)

VENDOR_ALIASES = {
    "openai": "openai", "system": "openai", "azure": "", "anthropic": "anthropic",
    "google": "google", "deepseek": "deepseek", "alibaba": "alibaba", "qwen": "alibaba",
    "zhipu": "zhipu", "moonshot": "moonshot", "xai": "xai", "meta": "meta", "mistral": "mistral",
    "cohere": "cohere", "amazon": "amazon", "aws": "amazon", "ai21": "ai21", "baidu": "baidu",
    "bytedance": "bytedance", "tencent": "tencent", "iflytek": "iflytek", "stepfun": "stepfun",
    "minimax": "minimax", "01ai": "01ai", "microsoft": "microsoft", "nvidia": "nvidia",
    "perplexity": "perplexity", "user": "", "organization": "", "library": "", "": "",
}
PROVIDER_NAME_VENDORS = {
    "anthropic": "anthropic", "meta": "meta", "amazon": "amazon", "mistral ai": "mistral",
    "mistral": "mistral", "cohere": "cohere", "ai21 labs": "ai21", "ai21": "ai21",
    "deepseek": "deepseek", "google": "google", "openai": "openai", "stability ai": "stability",
    "writer": "writer", "luma ai": "luma", "twelvelabs": "twelvelabs",
}


def _bedrock_vendor(model_id: str) -> str:
    m = model_id.lower()
    m = re.sub(r"^(us|eu|apac|us-gov|global)\.", "", m)
    head = m.split(".", 1)[0]
    return PROVIDER_NAME_VENDORS.get(head, VENDOR_ALIASES.get(head, ""))


def vendor_from_model(model_id: str, owned_by: str = "", provider_name: str = "") -> str:
    mid = (model_id or "").lower()
    if provider_name:
        v = PROVIDER_NAME_VENDORS.get(provider_name.lower().strip())
        if v:
            return v
    if "publishers/" in mid:
        m = re.search(r"publishers/([^/]+)/models/", mid)
        if m:
            return VENDOR_ALIASES.get(m.group(1), "")
    if re.match(r"^(us|eu|apac|us-gov|global)\.", mid) or re.match(
            r"^(anthropic|amazon|meta|mistral|cohere|ai21|deepseek|stability|writer|luma|twelvelabs)\.", mid):
        v = _bedrock_vendor(mid)
        if v:
            return v
    for pattern, vendor in MODEL_PREFIXES:
        if vendor and re.match(pattern, mid):
            return vendor
    if owned_by:
        v = VENDOR_ALIASES.get(owned_by.lower().strip(), "")
        if v:
            return v
    return ""


def vendor_from_owned_by(owned_by: str) -> str:
    return VENDOR_ALIASES.get((owned_by or "").lower().strip(), "")


def platform_from_host(host: str) -> str:
    h = (host or "").lower().split(":")[0]
    if not h:
        return ""
    if h == "api.openai.com" or h.endswith(".api.openai.com"):
        return "openai"
    if h.endswith(".openai.azure.com") or h.endswith(".cognitiveservices.azure.com"):
        return "azure"
    if h == "api.anthropic.com" or h.endswith(".anthropic.com"):
        return "anthropic"
    if h == "generativelanguage.googleapis.com":
        return "google-gemini"
    if "aiplatform.googleapis.com" in h:
        return "google-vertex"
    if h.startswith("bedrock-runtime.") or h.startswith("bedrock."):
        if h.endswith(".amazonaws.com"):
            return "aws-bedrock"
    return ""


def _label(platform: str) -> str:
    return PLATFORM_LABELS.get(platform, platform)


def _vendor_label(vendor: str) -> str:
    return VENDOR_LABELS.get(vendor, vendor or "未知")


def _body_text(body) -> str:
    if isinstance(body, str):
        return body[:6000].lower()
    if isinstance(body, (dict, list)):
        try:
            return json.dumps(body, ensure_ascii=False)[:6000].lower()
        except (TypeError, ValueError):
            return ""
    return ""


def classify(headers: dict, body, model_id: str, protocol: str = "", base_url: str = "",
             model_meta: dict | None = None) -> dict:
    """返回平台/厂商/官方/中转/逆向/置信度/证据。"""
    headers = {str(k).lower(): str(v) for k, v in (headers or {}).items()}
    text = _body_text(body)
    host = urlsplit(base_url).hostname or ""
    scores: dict[str, float] = {}
    vendor_scores: dict[str, float] = {}
    evidence: list[str] = []
    flags = {"official": False, "relay": False, "reverse": False}

    def add(platform: str, weight: float, why: str):
        scores[platform] = scores.get(platform, 0) + weight
        if why and why not in evidence:
            evidence.append(why)

    def add_vendor(vendor: str, weight: float, why: str = ""):
        if vendor:
            vendor_scores[vendor] = vendor_scores.get(vendor, 0) + weight
            if why and why not in evidence:
                evidence.append(why)

    # 域名只能说明"是不是官方直连"，不能证明"是哪家平台"：
    # 中转完全可能挂在任何域名上，且同域可转售多家模型。
    host_platform = platform_from_host(host)
    if host_platform:
        # 官方域名是较强证据，但仍低于"响应特征 + 模型元数据"
        add(host_platform, 2.0, f"域名 {host}")
        flags["official"] = host_platform in OFFICIAL_PLATFORMS
    elif host:
        # 非官方域名只记一次"中转"，不给任何平台加分
        add("relay", 1.2, f"非官方域名 {host}")
        flags["relay"] = True

    # 域名里的中转/渠道关键字
    low_host = host.lower()
    for name, words in RELAY_KEYWORDS.items():
        if any(w in low_host for w in words):
            if name == "ccmax":
                add("ccmax", 4.0, f"域名含 ccmax")
            else:
                add("relay", 1.0, f"域名含中转实现 {name}")

    # 响应头
    hkeys = set(headers)
    if any(k.startswith("x-amzn-") or k.startswith("x-amz-") for k in hkeys):
        add("aws-bedrock", 3.0, "响应头 x-amz-* / x-amzn-*")
    if any(k.startswith("x-ms-") for k in hkeys) or "apim-request-id" in hkeys:
        add("azure", 3.0, "响应头 x-ms-* / apim-request-id")
    if any(k.startswith("x-goog-") for k in hkeys):
        add("google-gemini", 2.0, "响应头 x-goog-*")
    if any(k.startswith("anthropic-") for k in hkeys):
        add("anthropic", 2.0, "响应头 anthropic-*")
    if any(k.startswith("openai-") for k in hkeys):
        add("openai", 2.0, "响应头 openai-*")

    server = headers.get("server", "").lower()
    if "google frontend" in server or "gfe/" in server:
        add("google-gemini", 2.0, f"Server: {server[:40]}")
    elif "microsoft-iis" in server or "azure" in server:
        add("azure", 2.0, f"Server: {server[:40]}")
    elif "amazon" in server or "awselb" in server:
        add("aws-bedrock", 1.5, f"Server: {server[:40]}")
    elif "cloudflare" in server or "cf-ray" in hkeys:
        add("relay", 0.8, "Cloudflare/CDN")
        flags["relay"] = True
    elif any(x in server for x in ("nginx", "openresty", "envoy", "caddy", "uvicorn", "gunicorn",
                                   "werkzeug", "express", "hypercorn")):
        add("relay", 0.5, f"Server: {server[:40]}")
        flags["relay"] = True
    if "via" in hkeys:
        add("relay", 0.4, f"Via: {headers['via'][:60]}")
        flags["relay"] = True

    for name, words in RELAY_KEYWORDS.items():
        probes = " ".join([low_host, server] + [f"{k} {v}" for k, v in headers.items()])
        if any(w in probes for w in words):
            if name == "ccmax":
                add("ccmax", 3.0, "响应头/域名含 ccmax 特征")
            else:
                add("relay", 0.8, f"中转实现特征 {name}")

    # 逆向/网页转 API 特征
    reverse_hits = []
    for k, v in headers.items():
        joined = f"{k} {v}".lower()
        for s in REVERSE_SIGNS:
            if s in joined and s not in reverse_hits:
                reverse_hits.append(s)
    for s in REVERSE_SIGNS:
        if s in (host + " " + text) and s not in reverse_hits:
            reverse_hits.append(s)
    if reverse_hits:
        add("reverse", 3.0, "逆向特征: " + ", ".join(reverse_hits[:4]))
        flags["reverse"] = True

    # 响应体
    if isinstance(body, dict):
        bid = str(body.get("id") or "").lower()
        obj = str(body.get("object") or "").lower()
        # 注意：以下都是"报文格式"特征。任何 OpenAI / Anthropic 兼容网关都会产出这种结构，
        # 因此只能说明"兼容哪家协议"，证明不了"就是那家的平台"——不参与平台打分，只记证据。
        if bid.startswith("chatcmpl-"):
            evidence.append("响应 id=chatcmpl-*（OpenAI 兼容格式，非平台证据）")
        elif bid.startswith("msg_"):
            evidence.append("响应 id=msg_*（Anthropic 兼容格式，非平台证据）")
        elif bid.startswith("resp_"):
            evidence.append("响应 id=resp_*（Responses 兼容格式，非平台证据）")
        if obj in ("chat.completion", "chat.completion.chunk"):
            evidence.append(f"响应 object={obj}（OpenAI 兼容格式）")
        elif obj == "response":
            evidence.append("响应 object=response（Responses 兼容格式）")
        # 真正的平台特征：只在确有厂商私有字段时加分
        if "system_fingerprint" in body or "service_tier" in body:
            add("openai", 0.4, "响应含 system_fingerprint/service_tier（OpenAI 私有字段）")
        if isinstance(body.get("candidates"), list):
            add("google-gemini", 1.0, "响应含 candidates（Gemini 私有结构）")
        if body.get("type") == "message" and isinstance(body.get("content"), list):
            evidence.append("响应为 Anthropic message 结构（兼容格式）")
        if "output" in body and "stopReason" in body:
            add("aws-bedrock", 1.5, "响应含 Converse output/stopReason（Bedrock 私有结构）")
        if isinstance(body.get("error"), dict):
            err = json.dumps(body["error"], ensure_ascii=False).lower()
            if "deploymentnotfound" in err:
                add("azure", 1.0, "错误体含 Azure DeploymentNotFound（私有特征）")
            if "invalid_request_error" in err:
                evidence.append("错误体 OpenAI 风格（兼容格式）")
        usage = body.get("usage") or {}
        if isinstance(usage, dict):
            if "prompt_tokens" in usage:
                evidence.append("usage.prompt_tokens（OpenAI 字段名）")
            if "cache_read_input_tokens" in usage:
                evidence.append("usage.cache_read_input_tokens（Anthropic 字段名）")
            if "cached_content_token_count" in usage:
                evidence.append("usage.cached_content_token_count（Gemini 字段名）")

    # 模型 ID / 元数据
    meta = model_meta or {}
    vendor = vendor_from_model(model_id, meta.get("owned_by", ""), meta.get("provider_name", ""))
    hint = (meta.get("vendor") or "").lower().strip()
    if hint and hint in VENDOR_LABELS and not vendor:
        vendor = hint
        add_vendor(hint, 0.4, f"配置声明厂商 {_vendor_label(hint)}")
    if vendor:
        add_vendor(vendor, 1.0, f"模型 {model_id} 归属 { _vendor_label(vendor) }")
    low_model = (model_id or "").lower()
    if re.match(r"^(us|eu|apac|us-gov|global)\.(anthropic|amazon|meta|mistral|cohere|ai21|deepseek)\.", low_model):
        add("aws-bedrock", 3.0, "模型 ID 为 Bedrock 复合 ID")
    if "publishers/" in low_model and "aiplatform" in (base_url or "").lower():
        add("google-vertex", 2.0, "模型路径为 Vertex publishers/*")

    # 协议只说明"用哪种报文格式调"，任何中转都能模拟，几乎不能证明平台身份。
    # 因此这里不再给平台加权重：只作为证据文字记录，不参与打分。
    if protocol:
        proto_txt = {"azure_openai": "Azure OpenAI", "bedrock": "Bedrock", "gemini": "Gemini",
                     "anthropic": "Anthropic", "openai_chat": "OpenAI Chat", "openai_responses": "OpenAI Responses"}.get(protocol, protocol)
        evidence.append(f"按 {proto_txt} 协议调用（仅说明报文格式，不作为平台依据）")


    # 模型回显与请求不一致
    mismatch = False
    if isinstance(body, dict):
        echoed = str(body.get("model") or "")
        if echoed and model_id and echoed.lower() != model_id.lower():
            mismatch = True
            evidence.append(f"响应模型名 {echoed} 与请求 {model_id} 不一致")

    # 选择平台
    platform_scores = {k: v for k, v in scores.items() if k not in ("reverse",)}
    top_platform, top_score = ("unknown", 0.0)
    if platform_scores:
        top_platform, top_score = max(platform_scores.items(), key=lambda kv: kv[1])
    if scores.get("reverse", 0) >= 3:
        platform = "reverse"
        top_score = max(top_score, scores["reverse"])
    elif scores.get("ccmax", 0) >= 3:
        platform = "ccmax"
        top_score = scores["ccmax"]
    elif top_score >= 1:
        platform = top_platform
    else:
        platform = "unknown"

    official = bool(flags["official"] and platform in OFFICIAL_PLATFORMS)
    if platform in ("relay", "ccmax", "reverse", "unknown"):
        official = False
    relay = bool(not official and (flags["relay"] or platform in ("relay", "ccmax", "reverse")))
    reverse = bool(flags["reverse"] or platform == "reverse")

    if platform == "openai" and not vendor:
        vendor = "openai"
    elif platform == "anthropic" and not vendor:
        vendor = "anthropic"
    elif platform == "google-gemini" and not vendor:
        vendor = "google"
    elif platform == "azure" and not vendor:
        vendor = "openai"
    if vendor_scores:
        vendor = max(vendor_scores.items(), key=lambda kv: kv[1])[0] if not vendor else vendor

    top_vendor_score = vendor_scores.get(vendor, 0)
    ambiguity = 0.0
    official_scores = {k: v for k, v in platform_scores.items() if k in OFFICIAL_PLATFORMS and v > 0}
    if len(official_scores) > 1:
        ranked = sorted(official_scores.values(), reverse=True)
        ambiguity = ranked[1] / max(ranked[0], 1)
    if top_score >= 3:
        conf = 0.9
    elif top_score >= 2:
        conf = 0.75
    elif top_score >= 1:
        conf = 0.6
    elif top_score > 0:
        conf = 0.35
    else:
        conf = 0.2
    if ambiguity > 0.8:
        conf = round(conf * 0.8, 2)
    if platform == "unknown":
        conf = min(conf, 0.3)
    conf = round(min(0.95, max(0.15, conf)), 2)

    return {
        "platform": platform, "platform_label": _label(platform),
        "vendor": vendor or "unknown", "vendor_label": _vendor_label(vendor or "unknown"),
        "official": official, "relay": relay, "reverse": reverse,
        "confidence": conf, "evidence": evidence[:14], "model_mismatch": mismatch,
        "host": host,
    }


def analyze_models(models: list[dict], headers: dict, base_url: str) -> dict:
    """分析 /models 列表：按厂商分组，判断是否混合资源。"""
    out, vendor_counts, suspicious = [], Counter(), []
    for m in models or []:
        mid = str(m.get("id") or m.get("name") or "").strip()
        if not mid:
            continue
        mid = re.sub(r"^models/", "", mid)
        owned = str(m.get("owned_by") or "")
        pname = str(m.get("provider_name") or m.get("publisher") or "")
        vendor = vendor_from_model(mid, owned, pname)
        if vendor:
            vendor_counts[vendor] += 1
        out.append({**m, "id": mid, "vendor": vendor or "unknown", "vendor_label": _vendor_label(vendor or "unknown")})
        owned_vendor = vendor_from_owned_by(owned)
        if owned_vendor and vendor and owned_vendor != vendor and owned not in ("system", "azure"):
            suspicious.append(f"{mid} 的 owned_by={owned}，但模型名看起来属于 {_vendor_label(vendor)}")

    known = {v: c for v, c in vendor_counts.items() if v != "unknown"}
    mixed = len(known) >= 2
    if mixed:
        names = "、".join(f"{_vendor_label(v)}（{c}）" for v, c in Counter(known).most_common())
        detail = f"模型列表横跨 {len(known)} 家厂商：{names}"
    elif known:
        v, c = next(iter(known.items()))
        detail = f"模型列表共 {sum(known.values())} 个模型，均归属 {_vendor_label(v)}（{c}）"
    else:
        detail = "模型列表没有可识别的厂商信息"
    hints = classify(headers or {}, {}, "", "", base_url)
    return {
        "models": out, "vendors": dict(known), "mixed": mixed, "mixed_detail": detail,
        "suspicious": suspicious[:10], "platform": hints["platform"], "platform_label": hints["platform_label"],
        "official": hints["official"], "relay": hints["relay"], "reverse": hints["reverse"],
        "confidence": hints["confidence"], "evidence": hints["evidence"],
    }


def channel_analysis(providers_list: list[dict], model_analysis: dict | None = None) -> dict:
    """把多个模型的结果汇总成渠道级结论，识别混合资源。"""
    infos = [p for p in (providers_list or []) if isinstance(p, dict)]
    platforms = sorted({p.get("platform", "unknown") for p in infos if p.get("platform")})
    vendors = sorted({p.get("vendor", "unknown") for p in infos if p.get("vendor") not in (None, "", "unknown")})
    if model_analysis:
        vendors = sorted(set(vendors) | set((model_analysis.get("vendors") or {}).keys()))
    official_platforms = [p for p in platforms if p in OFFICIAL_PLATFORMS]
    platform_mixed = (len(official_platforms) >= 2
                      or (len(official_platforms) >= 1 and any(p in ("relay", "ccmax", "reverse", "unknown") for p in platforms)))
    mixed = len(vendors) >= 2 or platform_mixed or bool(model_analysis and model_analysis.get("mixed"))
    if mixed:
        if model_analysis and model_analysis.get("mixed_detail"):
            detail = model_analysis["mixed_detail"]
        elif len(vendors) >= 2:
            detail = "测试结果覆盖 " + str(len(vendors)) + " 家厂商：" + "、".join(_vendor_label(v) for v in vendors)
        else:
            detail = "同一渠道同时命中官方平台与第三方中转平台"
    elif model_analysis and model_analysis.get("mixed_detail"):
        detail = model_analysis["mixed_detail"]
    elif platforms or vendors:
        parts = []
        if platforms:
            parts.append("平台 " + "、".join(_label(p) for p in platforms))
        if vendors:
            parts.append("厂商 " + "、".join(_vendor_label(v) for v in vendors))
        detail = " · ".join(parts)
    else:
        detail = "没有足够信息"
    return {
        "platforms": platforms, "platform_labels": [_label(p) for p in platforms],
        "vendors": vendors, "vendor_labels": [_vendor_label(v) for v in vendors],
        "mixed": mixed, "detail": detail,
        "suspicious": (model_analysis or {}).get("suspicious", []),
        "reverse": any(p.get("reverse") for p in infos),
        "official": bool(official_platforms) and len(official_platforms) == len(platforms),
    }
