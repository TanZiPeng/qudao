"""上游来源指纹库：判断一个渠道背后真正接的是哪家资源。

和 providers.py 的区别：providers 看"我们直连的这个域名是谁"；这里看"中转后面真正的上游是谁"。
中转通常会换掉域名和大部分响应头，但下面这些痕迹经常被原样透传：

  msg_id / tool_id  上游生成的消息 id、工具调用 id 前缀（msg_bdrk_、toolu_vrtx_、tooluse_ ...）
  body / stream     上游独有的响应字段（Azure 内容过滤、Vertex trafficType、Bedrock 调用指标 ...）
  header            没被中转清掉的响应头（x-amzn-bedrock-*、anthropic-ratelimit-unified-* ...）
  error             透传的上游错误原文（ValidationException、Improperly formed request ...）
  leak              中转为了伪装客户端偷偷注入的系统提示（Claude Code / Kiro / Antigravity）
  behavior          探针算出来的行为特征（输入 token 额外开销、非法参数被静默接受 ...）

每条签名 = (位置, 正则, 指向的平台, 权重, 说明)。权重约定：
  5 = 几乎唯一（单条即可定论）  3-4 = 强  1-2 = 弱，需叠加
签名是数据，新发现的痕迹直接往 SIGNATURES 里加一行即可，不用改识别逻辑。
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass

# 平台: (中文名, 模型家族)。同一家族内的平台互相竞争，跨家族不比较。
PLATFORMS = {
    "openai": ("OpenAI 官方 API", "openai"),
    "azure": ("Azure OpenAI", "openai"),
    "anthropic": ("Anthropic 官方 API（API Key）", "claude"),
    "ccmax": ("Claude 订阅号（CCMax / Claude Code OAuth）", "claude"),
    "kiro": ("Kiro / CodeWhisperer 逆向", "claude"),
    "aws-bedrock": ("AWS Bedrock", "claude"),
    "google-vertex": ("Google Vertex AI", "claude,gemini"),
    "antigravity": ("Antigravity 逆向（cloudcode-pa）", "claude,gemini"),
    "gemini-cli": ("Gemini CLI 逆向（cloudcode-pa）", "gemini"),
    "google-gemini": ("Gemini 原生 API（AI Studio）", "gemini"),
}
FAMILY_OF_VENDOR = {"openai": "openai", "anthropic": "claude", "google": "gemini"}


@dataclass(frozen=True)
class Sig:
    id: str
    where: str          # msg_id | tool_id | header_name | header | body | stream | error | leak | model | behavior
    pattern: str        # 不区分大小写的正则
    platforms: tuple
    weight: float
    note: str


S = Sig
SIGNATURES: list[Sig] = [
    # ---------------- OpenAI 官方 ----------------
    S("oa.hdr", "header_name", r"^openai-(organization|processing-ms|project|version)$", ("openai",), 4,
      "响应头 openai-*（Azure 不返回）"),
    S("oa.obfuscation", "stream", r'"obfuscation"\s*:', ("openai",), 3,
      "流式块带 obfuscation 填充字段（OpenAI 官方 2025 起默认开启）"),
    S("oa.tier", "body", r'"service_tier"\s*:\s*"(default|auto|flex|priority|scale)"', ("openai",), 1.5,
      "响应 service_tier 有值"),
    S("oa.err", "error", r"platform\.openai\.com|You exceeded your current quota|org-[A-Za-z0-9]{20,}", ("openai",), 3,
      "错误原文含 OpenAI 平台特征"),

    # ---------------- Azure OpenAI ----------------
    S("az.prompt_filter", "body", r'"prompt_filter_results"\s*:', ("azure",), 5, "响应含 prompt_filter_results（Azure 内容过滤）"),
    S("az.prompt_filter_s", "stream", r'"prompt_filter_results"\s*:', ("azure",), 5, "流式首块含 prompt_filter_results"),
    S("az.content_filter", "body", r'"content_filter_results"\s*:', ("azure",), 5, "choices 含 content_filter_results"),
    S("az.content_filter_s", "stream", r'"content_filter_(results|offsets)"\s*:', ("azure",), 5, "流式块含 content_filter_results"),
    S("az.hdr", "header_name", r"^(x-ms-region|x-ms-deployment-name|apim-request-id|azureml-model-session|x-ms-rai-invoked|x-ms-client-request-id)$",
      ("azure",), 4, "响应头 x-ms-* / apim-request-id"),
    S("az.err", "error", r"innererror|ResponsibleAIPolicyViolation|DeploymentNotFound|api-version|azure", ("azure",), 3,
      "错误原文含 Azure 特征"),

    # ---------------- Anthropic 官方 / 订阅号 ----------------
    S("an.msgid", "msg_id", r"^msg_01[A-Za-z0-9]{20,}$", ("anthropic", "ccmax"), 2, "消息 id msg_01*（Anthropic 自有接口）"),
    S("an.toolid", "tool_id", r"^toolu_01[A-Za-z0-9]{20,}$", ("anthropic", "ccmax"), 2, "工具 id toolu_01*（Anthropic 自有接口）"),
    S("an.reqid", "error", r'"request_id"\s*:\s*"req_0', ("anthropic", "ccmax"), 1.5, "错误体 request_id=req_*"),
    S("an.reqid_h", "header", r"^request-id: req_0", ("anthropic", "ccmax"), 1.5, "响应头 request-id: req_*"),
    S("an.rl_key", "header_name", r"^anthropic-ratelimit-(requests|tokens|input-tokens|output-tokens)-", ("anthropic",), 4,
      "API Key 专属限流头 anthropic-ratelimit-requests/tokens-*"),
    S("cc.rl_unified", "header_name", r"^anthropic-ratelimit-unified-", ("ccmax",), 5,
      "订阅号专属限流头 anthropic-ratelimit-unified-*（5 小时/周额度）"),
    S("cc.leak", "leak", r"claude code|anthropic'?s official cli", ("ccmax",), 5,
      "被注入了 Claude Code 系统提示（订阅号 OAuth 必须带）"),
    S("cc.err", "error", r"only authorized for use with claude code|oauth (token|authentication)|claude\.ai/(settings|upgrade)|usage limit.*reset",
      ("ccmax",), 4, "错误原文含订阅号/OAuth 特征"),

    # ---------------- AWS Bedrock ----------------
    S("br.msgid", "msg_id", r"^msg_bdrk_", ("aws-bedrock",), 5, "消息 id msg_bdrk_*"),
    S("br.toolid", "tool_id", r"^toolu_bdrk_", ("aws-bedrock",), 5, "工具 id toolu_bdrk_*"),
    S("br.metrics", "stream", r"amazon-bedrock-invocationMetrics", ("aws-bedrock",), 5, "流式尾块含 amazon-bedrock-invocationMetrics"),
    S("br.metrics_b", "body", r"amazon-bedrock-invocationMetrics|\"stopReason\".*\"output\"|\"output\".*\"stopReason\"",
      ("aws-bedrock",), 4, "响应含 Bedrock 调用指标 / Converse 结构"),
    S("br.hdr", "header_name", r"^x-amzn-bedrock-", ("aws-bedrock",), 5, "响应头 x-amzn-bedrock-*"),
    S("br.err", "error", r"ModelErrorException|Malformed input request|inferenceConfig|bedrock|model identifier is invalid|on-demand throughput isn",
      ("aws-bedrock",), 3, "错误原文含 Bedrock 特征"),
    S("aws.err", "error", r"ValidationException|ThrottlingException|ServiceQuotaExceededException", ("aws-bedrock", "kiro"), 1.5,
      "错误原文是 AWS 异常名（Bedrock 和 CodeWhisperer 共用）"),
    S("aws.reqid", "header_name", r"^x-amzn-requestid$", ("aws-bedrock", "kiro"), 1, "响应头 x-amzn-requestid（AWS 系）"),
    S("aws.tooluse", "tool_id", r"^tooluse_", ("aws-bedrock", "kiro"), 2.5, "工具 id tooluse_*（Converse / CodeWhisperer 风格）"),

    # ---------------- Kiro / CodeWhisperer ----------------
    S("ki.leak", "leak", r"\bkiro\b|amazon q\b|codewhisperer", ("kiro",), 5, "自报/系统提示含 Kiro / Amazon Q"),
    S("ki.err", "error", r"Improperly formed request|codewhisperer|CONTENT_LENGTH_EXCEEDS_THRESHOLD|INSUFFICIENT_MODEL_CAPACITY|MONTHLY_REQUEST_COUNT|q\.us-east-1\.amazonaws|kiro",
      ("kiro",), 4, "错误原文含 CodeWhisperer / Kiro 特征"),
    S("ki.model", "model", r"^claude-(sonnet|opus|haiku)-\d+\.\d+$|^auto$", ("kiro",), 0.5, "模型名用点号版本（Kiro 命名习惯）"),
    S("ki.params", "behavior", r"^invalid_param_accepted$", ("kiro", "antigravity", "gemini-cli"), 1.5,
      "temperature=7 这种非法值也成功（上游根本不收该参数）"),
    S("ki.maxtok", "behavior", r"^max_tokens_ignored$", ("kiro",), 2, "max_tokens 被无视（CodeWhisperer 不支持）"),
    S("ki.nocache", "behavior", r"^usage_without_cache_fields$", ("kiro",), 0.5, "Claude 的 usage 完全没有缓存字段（逆向常见）"),

    # ---------------- Google Vertex AI ----------------
    S("vx.msgid", "msg_id", r"^msg_vrtx_", ("google-vertex",), 5, "消息 id msg_vrtx_*（Vertex 上的 Claude）"),
    S("vx.toolid", "tool_id", r"^toolu_vrtx_", ("google-vertex",), 5, "工具 id toolu_vrtx_*（Vertex 上的 Claude）"),
    S("vx.traffic", "body", r'"trafficType"\s*:', ("google-vertex",), 5, "usageMetadata.trafficType（Vertex 专有）"),
    S("vx.traffic_s", "stream", r'"trafficType"\s*:', ("google-vertex",), 5, "流式 usageMetadata.trafficType"),
    S("vx.ctime", "body", r'"createTime"\s*:\s*"\d{4}-', ("google-vertex",), 3, "响应含 createTime（Vertex 专有）"),
    S("vx.ctime_s", "stream", r'"createTime"\s*:\s*"\d{4}-', ("google-vertex",), 3, "流式块含 createTime"),
    S("vx.safety", "body", r'"(severityScore|probabilityScore)"\s*:', ("google-vertex",), 3, "安全评分带 severityScore（Vertex 专有）"),
    S("vx.err", "error", r"aiplatform\.googleapis|projects/[^/\"]+/locations/|vertex ai|Publisher Model", ("google-vertex",), 4,
      "错误原文含 Vertex 特征"),

    # ---------------- Antigravity / Gemini CLI（cloudcode-pa）----------------
    S("ag.leak", "leak", r"antigravity|advanced agentic coding|google deepmind team", ("antigravity",), 5,
      "被注入了 Antigravity 系统提示"),
    S("ag.err", "error", r"antigravity", ("antigravity",), 4, "错误原文含 antigravity"),
    S("cp.err", "error", r"cloudcode-pa|v1internal|cloudaicompanion", ("antigravity", "gemini-cli"), 4,
      "错误原文含 cloudcode-pa / v1internal"),
    S("cp.wrap", "body", r'^\{\s*"response"\s*:\s*\{|"traceId"\s*:', ("antigravity", "gemini-cli"), 3,
      "响应被 {response:{...}} 包一层（cloudcode-pa 格式）"),
    S("cp.wrap_s", "stream", r'^\{\s*"response"\s*:\s*\{|"traceId"\s*:', ("antigravity", "gemini-cli"), 3, "流式块是 cloudcode-pa 包装格式"),
    S("ag.model", "model", r"-(high|low|medium)$|-thinking$|^gpt-oss-", ("antigravity",), 1, "模型名带 -high/-low/-thinking（Antigravity 命名）"),
    S("gc.leak", "leak", r"gemini cli|interactive cli agent", ("gemini-cli",), 4, "被注入了 Gemini CLI 系统提示"),

    # ---------------- Gemini 原生 AI Studio ----------------
    S("gm.err", "error", r"generativelanguage\.googleapis|API key not valid|API_KEY_INVALID|ai\.google\.dev|aistudio", ("google-gemini",), 4,
      "错误原文含 AI Studio 特征"),
    S("gm.plain", "behavior", r"^gemini_native_no_vertex_fields$", ("google-gemini",), 2,
      "原生 Gemini 响应有 responseId 但没有 createTime/trafficType"),

    # ---------------- 通用行为：注入开销 ----------------
    S("inj.small", "behavior", r"^overhead_small$", ("ccmax",), 1.5, "输入 token 有十几~几百的固定额外开销（短身份提示）"),
    S("inj.large", "behavior", r"^overhead_large$", ("antigravity", "kiro", "ccmax", "gemini-cli"), 2,
      "输入 token 有上千的固定额外开销（整段客户端系统提示）"),
    S("inj.none", "behavior", r"^overhead_none$", ("openai", "azure", "anthropic", "aws-bedrock", "google-vertex", "google-gemini"), 1,
      "没有额外输入开销（像直连 API）"),
]

_COMPILED = [(s, re.compile(s.pattern, re.I | re.S)) for s in SIGNATURES]


def new_obs() -> dict:
    return {k: [] for k in ("msg_id", "tool_id", "header_name", "header", "body", "stream", "error", "leak", "model", "behavior")}


def _dump(obj) -> str:
    if isinstance(obj, str):
        return obj
    try:
        return json.dumps(obj, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(obj)


def add_result(obs: dict, r) -> None:
    """把一次请求的 Result 拆进观测集合。"""
    for k, v in (r.headers or {}).items():
        obs["header_name"].append(k.lower())
        obs["header"].append(f"{k.lower()}: {v}")
    if r.raw is not None:
        (obs["error"] if not r.ok else obs["body"]).append(_dump(r.raw)[:8000])
    if r.error:
        obs["error"].append(r.error[:2000])
    obs["stream"].extend(r.raw_events or [])
    for ev in r.raw_events or []:  # 流式事件里也可能带消息 id
        m = re.search(r'"id"\s*:\s*"((?:msg|chatcmpl|resp)_?[^"]+)"', ev)
        if m:
            obs["msg_id"].append(m.group(1))
    if isinstance(r.raw, dict):
        for key in ("id", "responseId"):
            if r.raw.get(key):
                obs["msg_id"].append(str(r.raw[key]))
    obs["tool_id"].extend(str(t.get("id") or "") for t in r.tool_calls or [] if t.get("id"))
    if r.model:
        obs["model"].append(r.model)


def derive_behavior(obs: dict) -> None:
    """从已有观测推导组合特征（不需要额外请求）。"""
    text = "\n".join(obs["body"] + obs["stream"])
    if '"candidates"' in text and '"responseId"' in text and "createTime" not in text and "trafficType" not in text \
            and not re.search(r'"response"\s*:\s*\{', text):
        obs["behavior"].append("gemini_native_no_vertex_fields")


def match(obs: dict) -> list[dict]:
    hits, seen = [], set()
    for sig, rx in _COMPILED:
        for val in obs.get(sig.where, []):
            if val and rx.search(val):
                if sig.id not in seen:
                    seen.add(sig.id)
                    hits.append({"sig": sig.id, "where": sig.where, "platforms": list(sig.platforms),
                                 "weight": sig.weight, "note": sig.note, "sample": val[:120]})
                break
    return hits


def detect(obs: dict, family: str = "") -> dict:
    """返回 {family, best, label, confidence, ranking, hits, verdict}。family 为空时在全部平台中比较。"""
    derive_behavior(obs)
    hits = match(obs)
    allowed = [p for p, (_, fam) in PLATFORMS.items() if not family or family in fam.split(",")]
    scores = {p: 0.0 for p in allowed}
    for h in hits:
        share = [p for p in h["platforms"] if p in scores]
        for p in share:
            # 多平台共享的签名按平台数摊薄，避免"弱共用特征"把多个平台一起抬高
            scores[p] += h["weight"] / (1 + 0.5 * (len(share) - 1))
    ranking = sorted(({"platform": p, "label": PLATFORMS[p][0], "score": round(s, 2)} for p, s in scores.items()),
                     key=lambda x: -x["score"])
    top = ranking[0] if ranking else {"platform": "unknown", "label": "无法判定", "score": 0}
    second = ranking[1]["score"] if len(ranking) > 1 else 0.0
    margin = top["score"] - second
    if top["score"] >= 5 and margin >= 3:
        conf, verdict = 0.9, "确定"
    elif top["score"] >= 3 and margin >= 2:
        conf, verdict = 0.75, "很可能"
    elif top["score"] >= 2 and margin >= 1:
        conf, verdict = 0.55, "倾向"
    else:
        conf, verdict = 0.2, "无法判定"
    best = top["platform"] if verdict != "无法判定" else "unknown"
    rebuilt = _looks_rebuilt(obs)
    return {"family": family or "all", "best": best,
            "label": PLATFORMS[best][0] if best in PLATFORMS else "无法判定",
            "verdict": verdict, "confidence": conf, "ranking": ranking[:5], "hits": hits,
            "relay_rebuilt": rebuilt}


def _looks_rebuilt(obs: dict) -> bool:
    """中转自己重写了响应（id 是 uuid/随机串，没有任何上游原生字段）→ 能用的痕迹会少很多。"""
    ids = obs["msg_id"]
    if not ids:
        return True
    uuidish = re.compile(r"^(chatcmpl-|msg_|resp_)?[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}$", re.I)
    return all(uuidish.match(i) for i in ids)


def family_for(vendor: str, protocol: str = "") -> str:
    if vendor in FAMILY_OF_VENDOR:
        return FAMILY_OF_VENDOR[vendor]
    return {"azure_openai": "openai", "anthropic": "claude", "gemini": "gemini"}.get(protocol, "")


def summary_from_checks(checks: list[dict]) -> dict | None:
    """从一个目标的检查结果里取出上游指纹结论，给总览表 / Web 列表用。没跑 upstream 探针时返回 None。"""
    src = next((c for c in checks if c.get("id") == "upstream.source"), None)
    if not src:
        return None
    m = src.get("metrics") or {}
    mix = m.get("mix") or {}
    dist = [x for x in mix.get("dist") or [] if x.get("platform") != "unknown"]
    short = lambda s: (s or "").split("（")[0]  # noqa: E731
    if mix.get("mixed"):
        label = "混合：" + " / ".join(f'{short(x["label"])} {x["pct"]:.0%}' for x in dist)
    elif m.get("best") and m["best"] != "unknown":
        label = short(m.get("label")) + ("" if m.get("verdict") == "确定" else f'（{m.get("verdict")}）')
    else:
        label = "无法判定"
    return {"label": label, "platform": m.get("best", "unknown"), "verdict": m.get("verdict"),
            "confidence": m.get("confidence"), "mixed": bool(mix.get("mixed")),
            "mix": [{"platform": x["platform"], "label": short(x["label"]), "pct": x["pct"], "count": x["count"]} for x in dist],
            "detail": src.get("detail", "")}
