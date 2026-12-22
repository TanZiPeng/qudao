"""Redacted evidence for supplier review. Signals do not authenticate an upstream."""

import re

from .catalog import CATALOG, NON_CHAT


HEADERS = {
    "openai": ("x-request-id", "openai-processing-ms", "openai-version"),
    "anthropic": ("request-id", "anthropic-ratelimit-requests-limit", "anthropic-organization-id"),
    "gemini": ("x-goog-request-id", "x-guploader-uploadid"),
    "azure": ("apim-request-id", "x-ms-region", "x-ms-request-id"),
    "bedrock": ("x-amzn-requestid", "x-amzn-bedrock-invocation-latency"),
    "studio": ("x-goog-request-id", "x-guploader-uploadid"),
    "vertex": ("x-goog-request-id", "x-cloud-trace-context"),
}
SOURCE = {
    "gpt_sub": "核验 GPT 订阅授权、转供许可与实际额度",
    "ccmax": "核验 Max 授权、账号归属及窗口限额",
    "kiro": "核验 Kiro 使用许可与计费凭证",
    "antigravity": "核验 Antigravity 授权与项目配额",
}
RELAY_HEADERS = ("x-new-api-version", "x-new-api-request-id", "x-oneapi-request-id",
                 "x-oneapi-request-id", "new-api-request-id")
DIMENSIONS = {"text-embedding-3-small": 1536, "text-embedding-3-large": 3072,
              "text-embedding-ada-002": 1536}


def profile_name(model):
    name = model.lower()
    for pattern, label in (
        (r"^gpt-4\.1(?:-|$)", "GPT-4.1"), (r"^gpt-4o(?:-|$)", "GPT-4o"),
        (r"^(?:gpt-5|o[134])(?:[.-]|$)", "OpenAI 推理系列"),
        (r"^(?:[a-z-]+\.)?(?:anthropic\.)?claude-(?:3|(?:opus|sonnet|haiku)-(?:4|5|6))", "Claude 3 / 4 / 5"),
        (r"^gemini-2\.5-", "Gemini 2.5"), (r"^gemini-2\.0-", "Gemini 2.0"),
        (r"^text-embedding-", "OpenAI 向量"), (r"^gpt-image-", "GPT Image"),
        (r"^jina-reranker-", "Jina Reranker"),
    ):
        if re.search(pattern, name):
            return label
    return "通用协议规则"


def profile_probe(model, protocol):
    family = profile_name(model)
    if protocol in ("chat", "responses") and family in ("GPT-4.1", "GPT-4o"):
        if not model.lower().startswith("gpt-4o-2024-05"):
            return "schema"
    if protocol in ("gemini", "vertex") and family == "Gemini 2.5":
        return "schema"
    if protocol in ("anthropic", "bedrock") and family == "Claude 3 / 4 / 5":
        return "stop"
    return None


def evidence(kind, protocol, model, observations):
    checks = []
    count = len(observations)

    def signal(name, detail, warning):
        checks.append(dict(name=name, ok=True, warning=bool(warning), detail=detail))

    if kind in SOURCE:
        relay = sum(any(str(name).lower() in RELAY_HEADERS and str(value).strip()
                        for name, value in (headers or {}).items())
                    for headers, data, result in observations)
        relay_note = (f"；{relay}/{count} 次响应含 new-api/one-api 中转特征，"
                      "需核对中转渠道配置与上游资源授权") if relay else ""
        signal("来源需人工核验",
               SOURCE[kind] + "；接口响应无法证明上游订阅或转售来源（经 NewAPI 等中转同样无法判定）"
               + relay_note + "；此项仅作审核提示，不单独判失败", True)
    else:
        matches = sum(any(headers.get(key) for key in HEADERS[kind]) for headers, data, result in observations)
        signal("渠道响应头", f"{matches}/{count} 次含渠道相关标记；代理可增删响应头", not matches)
    if protocol == "embeddings":
        dimensions = {len(data["data"][0]["embedding"]) for headers, data, result in observations}
        vectors = {tuple(data["data"][0]["embedding"]) for headers, data, result in observations}
        expected = DIMENSIONS.get(model.lower())
        checks.append(dict(name="向量维度稳定性", ok=len(dimensions) == 1,
                           detail="实测维度：" + "、".join(map(str, sorted(dimensions)))))
        signal("随机输入区分度", f"{count} 组随机输入返回 {len(vectors)} 个不同向量", len(vectors) != count)
        if expected:
            signal("默认维度", f"未指定 dimensions 时参考 {expected} 维", dimensions != {expected})
    if protocol in NON_CHAT:
        return checks
    if protocol != "azure" and CATALOG[kind]["family"].lower() not in model.lower() and not (
            CATALOG[kind]["family"] == "GPT" and profile_name(model) == "OpenAI 推理系列"):
        signal("跨系列或别名", "申报渠道系列与模型名称不同，核验网关路由与映射", True)
    if protocol == "azure" or kind == "azure":
        signal("部署映射", "部署名不代表实际模型，需核对 Azure 部署记录和版本", True)
    if protocol == "bedrock" or kind == "bedrock":
        signal("推理配置", "Converse 不保证回传型号，核对区域、推理配置和调用日志", True)
    if kind == "vertex":
        signal("项目与区域", "核对 GCP 项目、区域、服务账号权限与计费归属；中转无法证明项目来源", True)
    if profile_name(model) == "通用协议规则":
        signal("模型覆盖", "未匹配专用规则，仅执行通用协议与能力检查", True)
    if profile_name(model) in ("OpenAI 推理系列", "Gemini 2.5"):
        reported = sum(type(result.reasoning_tokens) is int for headers, data, result in observations)
        signal("推理用量字段", f"{reported}/{count} 次报告推理用量；简单回显可为零，不能据此认定推理能力", False)
    identifiers, complete, malformed, normal, accounted = [], 0, 0, 0, 0
    for headers, data, result in observations:
        identity = data.get("id") or data.get("responseId") or headers.get("x-amzn-requestid")
        if isinstance(identity, str) and identity:
            identifiers.append(identity)
        normal += result.finish_reason == "stop"
        if protocol in ("chat", "azure"):
            complete += data.get("object") == "chat.completion" and data["choices"][0]["message"].get("role") == "assistant"
        elif protocol == "responses":
            complete += data.get("object") == "response" and data.get("status") == "completed"
        elif protocol == "anthropic":
            complete += data.get("type") == "message" and data.get("role") == "assistant"
        elif protocol == "bedrock":
            complete += data["output"]["message"].get("role") == "assistant" and "metrics" in data
        else:
            complete += data["candidates"][0]["content"].get("role") == "model" and "modelVersion" in data
        incoming, outgoing = result.input_tokens, result.output_tokens
        if incoming is None or outgoing is None:
            continue
        accounted += 1
        if any(type(value) is not int or value < 0 for value in (incoming, outgoing)) or not outgoing:
            malformed += 1
            continue
        usage = data.get("usage") or {}
        total = usage.get("total_tokens", usage.get("totalTokens"))
        if (protocol in ("chat", "azure", "responses") and total is not None and incoming + outgoing != total
                or result.reasoning_tokens is not None and
                (type(result.reasoning_tokens) is not int or not 0 <= result.reasoning_tokens <= outgoing)):
            malformed += 1
    signal("协议特征字段", f"角色或对象结构符合 {complete}/{count}；正常结束 {normal}/{count}",
           complete != count or normal != count)
    signal("响应标识去重", f"{count} 次随机挑战，获得 {len(set(identifiers))} 个不同标识",
           len(set(identifiers)) != count)
    checks.append(dict(name="计量一致性", ok=not malformed, warning=not malformed and accounted != count,
                       detail=f"{accounted}/{count} 次返回输入输出用量，{malformed} 次数值矛盾"))
    return checks
