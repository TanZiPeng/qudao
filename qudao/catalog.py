"""Acceptance profiles. Thresholds are buyer defaults, not vendor SLAs."""

import ipaddress
import re
from urllib.parse import urlsplit


OPERATION_PATH = re.compile(
    r"/(?:"
    r"models/[^/]+:(?:streamGenerateContent|generateContent)"
    r"|[^/]+:(?:streamGenerateContent|generateContent)"
    r"|model/[^/]+/converse(?:-stream)?"
    r"|chat/completions|responses|messages|embeddings|images/generations|rerank|models"
    r"|converse-stream|converse"
    r")$"
)


PROTOCOLS = {
    "chat": "OpenAI (/v1/chat/completions)",
    "responses": "OpenAI Response (/v1/responses)",
    "anthropic": "Anthropic (/v1/messages)",
    "gemini": "Gemini (/v1beta/models/{model}:generateContent)",
    "embeddings": "Embeddings (/v1/embeddings)",
    "images": "Image Generation (/v1/images/generations)",
    "rerank": "Jina Rerank (/rerank)",
    "azure": "Azure OpenAI v1 (/openai/v1/chat/completions)",
    "bedrock": "Bedrock Converse (/model/{model}/converse)",
    "vertex": "Vertex AI (/models/{model}:generateContent)",
}
NON_CHAT = {"embeddings", "images", "rerank"}
PERFORMANCE = dict(stream_samples=5, max_ttft_p10_ms=2000, max_ttft_avg_ms=4000,
                   max_ttft_p95_ms=8000, min_tps=8, min_cache_hit=50, cache_samples=5, require_limit=True,
                   require_incremental=True, require_profile=True, require_multiturn=True,
                   require_signature=True, require_params=True, require_cutoff=True,
                   require_identity=True, require_cache=True)


def effective_policy(policy, protocol):
    if protocol in NON_CHAT:
        return dict(policy, require_stream=False, require_tools=False, require_limit=False,
                    require_profile=False, require_multiturn=False, require_signature=False,
                    require_params=False, require_cutoff=False, require_identity=False,
                    require_cache=False)
    return policy


def _without_operation(url):
    base = url.rstrip("/")
    while True:
        stripped = OPERATION_PATH.sub("", base).rstrip("/")
        if stripped == base:
            return base
        base = stripped


def endpoint_base(url, protocol):
    base = _without_operation(url)
    if protocol == "anthropic":
        return base.removesuffix("/v1beta").removesuffix("/v1")
    if protocol == "bedrock":
        return base
    if protocol == "rerank":
        return base.removesuffix("/v1beta").removesuffix("/v1") + "/v1"
    if protocol == "vertex":
        if re.search(r"/publishers/[^/]+$", base):
            return base
        return base if base.endswith(("/v1", "/v1beta")) else base + "/v1"
    if protocol == "azure":
        return base.removesuffix("/openai/v1").removesuffix("/openai") + "/openai/v1"
    base = base.removesuffix("/v1beta").removesuffix("/v1")
    return base + ("/v1beta" if protocol == "gemini" else "/v1")


def profile(family, name, protocols, example, model, hint, features, probes, samples, latency):
    policy = dict(samples=samples, min_success=100, max_p95_ms=latency,
                  require_stream=True, require_tools=True, **PERFORMANCE)
    policy["require_signature"] = family == "Claude"
    probes = [*probes, "提示缓存"] if "提示缓存" not in probes else list(probes)
    return dict(family=family, name=name, native=protocols.split(), protocols=list(PROTOCOLS), example=example,
                model=model, hint=hint, features=features, probes=probes, policy=policy)


CATALOG = {
    "azure": profile("GPT", "Azure OpenAI", "azure", "https://resource.openai.azure.com",
                     "my-gpt-deployment", "填写 Azure 资源根地址和部署名称，而非基础模型名。",
                     ["Azure 资源专属域名，v1 Chat 接口", "核对部署映射、区域与配额；响应模型名可能不同于部署名"],
                     ["基础回显", "协议结构", "全程耗时", "流式测速", "真假流式", "工具参数", "输出上限",
                      "模型专用探针", "多轮对话", "知识截止", "身份询问", "temperature 参数校验",
                      "部署映射复核", "平台响应头"],
                     5, 12000),
    "openai": profile("GPT", "OpenAI 官方 API", "responses chat embeddings images", "https://api.openai.com",
                      "gpt-4.1", "使用 OpenAI 项目 API Key，支持 Responses 和 Chat。",
                      ["直连时校验官方 API 域名", "核对返回模型版本、项目用量与速率限制"],
                      ["基础回显", "协议结构", "全程耗时", "流式测速", "真假流式", "工具参数", "输出上限",
                       "模型专用探针", "多轮对话", "知识截止", "身份询问", "temperature 参数校验",
                       "OpenAI 项目用量与平台响应头复核"],
                      5, 10000),
    "gpt_sub": profile("GPT", "GPT 订阅渠道", "responses chat", "https://gateway.example.com",
                       "gpt-4.1", "仅限已授权的兼容网关。ChatGPT 订阅不等于 API 额度。",
                       ["兼容接口不能证明订阅来源", "人工核对使用授权、限额及服务连续性"],
                       ["基础回显", "协议结构", "全程耗时", "流式测速", "真假流式", "工具参数", "输出上限",
                        "模型专用探针", "多轮对话", "知识截止", "身份询问", "temperature 参数校验",
                        "订阅来源与额度复核"],
                       8, 15000),
    "anthropic": profile("Claude", "Anthropic 原生 API", "anthropic", "https://api.anthropic.com",
                         "claude-sonnet-4-20250514",
                         "使用 Anthropic 官方 API Key；也支持 NewAPI 等中转地址，模型列表查询 /v1/models。",
                         ["Messages 内容块、工具参数与 thinking signature",
                          "官方地址自动直连，中转地址自动按兼容网关；核对组织与账单"],
                         ["基础回显", "协议结构", "全程耗时", "流式测速", "真假流式", "工具参数", "输出上限",
                          "停止序列透传", "Claude 签名标签", "多轮对话", "知识截止", "身份询问",
                          "temperature 参数校验", "Anthropic 平台响应头与组织额度复核"],
                         5, 10000),
    "bedrock": profile("Claude", "AWS Bedrock", "bedrock", "https://bedrock-runtime.us-east-1.amazonaws.com",
                       "us.anthropic.claude-sonnet-4-20250514-v1:0", "使用 Bedrock API Key 和 Claude 模型或推理配置 ID。",
                       ["Converse / ConverseStream 二进制事件流", "核对区域、推理配置与 AWS 用量；不收集 AK/SK"],
                       ["基础回显", "协议结构", "全程耗时", "x-amzn-requestid 请求标识", "流式测速", "真假流式",
                        "工具参数", "输出上限", "停止序列透传", "Claude 签名标签", "多轮对话", "知识截止",
                        "身份询问", "temperature 参数校验", "推理配置复核"],
                       5, 12000),
    "ccmax": profile("Claude", "CCMax 订阅渠道", "anthropic chat", "https://gateway.example.com",
                     "claude-sonnet-4-20250514", "填写根地址，只接受授权网关密钥。",
                     ["Messages 的内容块和工具参数", "不能凭接口认定 Max 权益，核验账号授权和上限"],
                     ["基础回显", "协议结构", "全程耗时", "流式测速", "真假流式", "工具参数", "输出上限",
                      "停止序列透传", "Claude 签名标签", "多轮对话", "知识截止", "身份询问",
                      "temperature 参数校验", "来源与窗口限额复核"],
                     8, 16000),
    "kiro": profile("Claude", "Kiro 渠道", "anthropic chat", "https://gateway.example.com",
                    "claude-sonnet-4-20250514", "仅测试授权的兼容接口，不接收 IDE 凭据。",
                    ["核对声明模型与响应系列", "检查服务条款、转供许可和额度，不据此认证 Kiro 来源"],
                    ["基础回显", "协议结构", "全程耗时", "流式测速", "真假流式", "工具参数", "输出上限",
                     "停止序列透传", "Claude 签名标签", "多轮对话", "知识截止", "身份询问",
                     "temperature 参数校验", "Kiro 授权与凭据复核"],
                    10, 18000),
    "gemini": profile("Gemini", "Gemini 原生 API", "gemini", "https://generativelanguage.googleapis.com",
                      "gemini-2.5-flash",
                      "使用 Gemini API Key；支持 NewAPI 等兼容中转，模型列表支持 /v1beta/models 与 /v1/models。",
                      ["generateContent 与 SSE 流式响应", "官方地址直连，中转地址自动兼容；核对项目配额、账单与响应头"],
                      ["基础回显", "协议结构", "全程耗时", "流式测速", "真假流式", "工具参数", "输出上限",
                       "模型专用探针", "多轮对话", "知识截止", "身份询问", "temperature 参数校验",
                       "Gemini 原生中转与平台响应头复核"],
                      5, 10000),
    "vertex": profile("Gemini", "Vertex AI", "vertex",
                      "https://us-central1-aiplatform.googleapis.com/v1/projects/my-project/locations/us-central1/publishers/google",
                      "gemini-2.5-flash", "填至 publishers/google，使用短期 OAuth 访问令牌。",
                      ["项目与区域路径、Bearer 鉴权", "核对项目 IAM、区域和计费用量"],
                      ["基础回显", "协议结构", "全程耗时", "流式测速", "真假流式", "工具参数", "输出上限",
                       "模型专用探针", "多轮对话", "知识截止", "身份询问", "temperature 参数校验",
                       "项目/区域与平台响应头复核"],
                      5, 10000),
    "antigravity": profile("Gemini", "Antigravity 反重力", "gemini chat", "https://gateway.example.com",
                           "gemini-2.5-flash", "仅授权网关，填写根地址。",
                           ["核对 Gemini 版本和工具返回", "IDE 来源不可通过兼容接口证实，需单独核验授权"],
                           ["基础回显", "协议结构", "全程耗时", "流式测速", "真假流式", "工具参数", "输出上限",
                            "模型专用探针", "多轮对话", "知识截止", "身份询问", "temperature 参数校验",
                            "反重力来源与配额复核"],
                           10, 16000),
    "studio": profile("Gemini", "Google AI Studio", "gemini", "https://generativelanguage.googleapis.com",
                      "gemini-2.5-flash", "使用 Gemini Developer API 密钥，不要在地址中携带 key。",
                      ["generateContent 和 SSE 流式响应", "核对 modelVersion、项目配额和计费层级"],
                      ["基础回显", "协议结构", "全程耗时", "流式测速", "真假流式", "工具参数", "输出上限",
                       "模型专用探针", "多轮对话", "知识截止", "身份询问", "temperature 参数校验",
                       "Google 配额与平台响应头复核"],
                      5, 9000),
}


OFFICIAL = {
    "openai": r"api\.openai\.com/v1",
    "anthropic": r"api\.anthropic\.com",
    "azure": r"[a-z0-9-]+\.(?:openai\.azure\.com|services\.ai\.azure\.com)/openai/v1",
    "bedrock": r"bedrock-runtime\.[a-z0-9-]+\.amazonaws\.com",
    "gemini": r"generativelanguage\.googleapis\.com/v1beta",
    "studio": r"generativelanguage\.googleapis\.com/v1beta",
    "vertex": r"(?:[a-z0-9-]+-)?aiplatform\.googleapis\.com/v1/projects/[a-z0-9-]+/locations/[a-z0-9-]+/publishers/google",
}


def is_official_url(kind, protocol, url):
    if kind not in OFFICIAL or protocol not in CATALOG[kind]["native"]:
        return False
    parsed = urlsplit(endpoint_base(url, protocol))
    return bool(re.fullmatch(OFFICIAL[kind], (parsed.hostname or "") + parsed.path))


def validate_endpoint(kind, protocol, url, gateway=False):
    if kind not in CATALOG or protocol not in PROTOCOLS:
        raise ValueError("未知渠道或接入协议")
    if not re.fullmatch(r"https://[a-zA-Z0-9.-]+(?:/[a-zA-Z0-9_.:%-]+)*/?", url):
        raise ValueError("请使用 HTTPS 地址，不含端口、查询参数和凭据")
    parsed = urlsplit(url.rstrip("/"))
    host = parsed.hostname or ""
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        raise ValueError("请填写有效的公网域名和路径")
    if "." not in host or any(part in (".", "..") for part in parsed.path.split("/")):
        raise ValueError("请填写有效的公网域名和路径")


def validate_model(kind, protocol, model, gateway=False):
    direct = not gateway and kind in OFFICIAL and protocol in CATALOG[kind]["native"]
    if not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._:-]{0,199}", model):
        raise ValueError("仅填写模型或部署 ID，不含 URL 路径")
    if direct and kind == "bedrock" and not re.fullmatch(r"(?:[a-z]+\.)?anthropic\.claude-[a-zA-Z0-9.:-]+", model):
        raise ValueError("请输入 Claude 模型或跨区域推理配置 ID")


def validate_target(kind, protocol, url, model, gateway=None):
    if gateway is None:
        gateway = not is_official_url(kind, protocol, url)
    validate_endpoint(kind, protocol, url, gateway)
    validate_model(kind, protocol, model, gateway)
