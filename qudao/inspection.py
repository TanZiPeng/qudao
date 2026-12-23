"""Bounded acceptance suite using the existing protocol codecs, not their local transports."""

import base64
import binascii
import json
import math
import re
import secrets
import time
from collections import Counter
from urllib.parse import urlsplit

from .adapters import Anthropic, Bedrock, Gemini, OpenAIChat, OpenAIResponses
from .catalog import CATALOG, NON_CHAT, PERFORMANCE, effective_policy, endpoint_base
from .core import Call, Result
from .evidence import evidence, profile_name, profile_probe
from .model_families import supports_temperature
from .performance import copy_call, performance, sample_text


PROBE_GROUPS = [
    ("basic", "基础请求"),
    ("stream", "流式测速"),
    ("profile", "模型专用探针"),
    ("limit", "输出上限透传"),
    ("tools", "工具参数校验"),
    ("signature", "Claude 签名标签"),
    ("params", "参数校验"),
    ("multiturn", "多轮对话"),
    ("cutoff", "知识截止"),
    ("identity", "身份询问"),
    ("cache", "提示缓存命中率"),
]
PROBE_LABELS = dict(PROBE_GROUPS)
PROBE_ORDER = {key: index for index, (key, _) in enumerate(PROBE_GROUPS)}
CHECK_GROUPS = {
    "stream": {"流式挑战成功率", "吞吐量计量复核", "流式分块复核", "真假流式（持续增量）",
               "TTFT P10", "平均首 token", "TTFT P95", "输出速度 P10"},
    "profile": {"随机 JSON Schema 约束", "停止序列透传", "模型专用探针"},
    "limit": {"输出上限透传"},
    "tools": {"工具参数校验"},
    "signature": {"Claude 签名标签"},
    "params": {"temperature 参数校验", "不支持参数校验"},
    "multiturn": {"多轮对话记忆"},
    "cutoff": {"知识截止"},
    "identity": {"身份询问"},
    "cache": {"提示缓存命中率"},
}


def check_group(name):
    for group, names in CHECK_GROUPS.items():
        if name in names:
            return group
    return "basic"


def merge_result(old, new, groups):
    selected = set(groups or ())
    for check in old.get("checks", []):
        check.setdefault("group", check_group(check["name"]))
    kept = [check for check in old.get("checks", [])
            if check.get("group") not in selected]
    merged_checks = kept + [dict(check, group=check.get("group") or check_group(check["name"]))
                            for check in new.get("checks", [])]
    merged_checks.sort(key=lambda check: PROBE_ORDER.get(check.get("group"), 99))
    result = dict(old)
    result["checks"] = merged_checks
    result["passed"] = all(check.get("ok") for check in merged_checks)
    if "basic" in selected:
        result["success"] = new.get("success")
        result["p95_ms"] = new.get("p95_ms")
    if "stream" in selected:
        result["metrics"] = new.get("metrics")
    if "cache" in selected:
        result["cache"] = new.get("cache")
    if new.get("profile"):
        result["profile"] = new["profile"]
    return result


SENSITIVE_QUERY = re.compile(r"(?i)([?&](?:key|api[-_]?key|token|access_token|secret|signature|sig)=)[^&]*")
SENSITIVE_HEADER = ("authorization", "api-key", "api_key", "x-api-key", "x-goog-api-key",
                    "cookie", "token", "secret")
TRANSCRIPT_BODY_LIMIT = 6000
TRANSCRIPT_STREAM_LIMIT = 6000
TRANSCRIPT_HEADER_VALUE_LIMIT = 300


class _CaptureStream:
    def __init__(self, stream, buffer, limit):
        self.stream = stream
        self.buffer = buffer
        self.limit = limit

    def _capture(self, data):
        if isinstance(data, (bytes, bytearray)) and len(self.buffer) < self.limit:
            self.buffer.extend(data[:self.limit - len(self.buffer)])
        return data

    def read1(self, size):
        return self._capture(self.stream.read1(size))

    def readline(self, size=-1):
        return self._capture(self.stream.readline(size))

    def read(self, size=-1):
        reader = self.stream.read if hasattr(self.stream, "read") else self.stream.read1
        return self._capture(reader(size))

    def __iter__(self):
        for chunk in self.stream:
            yield self._capture(chunk)


def _clean_text(value, key):
    text = value if isinstance(value, str) else str(value)
    if key:
        text = text.replace(key, "[已隐藏]")
    return text


def _safe_url(url, key):
    return SENSITIVE_QUERY.sub(r"\1[已隐藏]", _clean_text(url, key))


def _safe_headers(headers, key):
    result = {}
    for name, value in list((headers or {}).items()):
        name = str(name)
        if any(token in name.lower() for token in SENSITIVE_HEADER):
            result[name] = "[已隐藏]"
            continue
        text = _clean_text(value, key)
        result[name] = text if len(text) <= TRANSCRIPT_HEADER_VALUE_LIMIT else \
            text[:TRANSCRIPT_HEADER_VALUE_LIMIT] + "…"
    return result


def _clip(value, key, limit=TRANSCRIPT_BODY_LIMIT):
    if isinstance(value, (dict, list)):
        try:
            text = json.dumps(value, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            text = str(value)
    elif isinstance(value, (bytes, bytearray)):
        text = bytes(value).decode("utf-8", "replace")
    else:
        text = str(value)
    text = _clean_text(text, key)
    return text if len(text) <= limit else text[:limit] + f"\n…（已截断，共 {len(text)} 字符）"


VENDOR_WORDS = {
    "openai": ("openai", "chatgpt", "gpt"),
    "anthropic": ("anthropic", "claude"),
    "google": ("google", "deepmind", "gemini", "bard"),
    "deepseek": ("deepseek",),
    "alibaba": ("alibaba", "qwen", "通义", "阿里"),
    "zhipu": ("zhipu", "glm", "智谱"),
    "moonshot": ("moonshot", "kimi"),
    "xai": ("xai", "grok"),
    "meta": ("meta", "llama"),
    "microsoft": ("microsoft", "copilot"),
}
REFUSAL_WORDS = ("i am an ai", "large language model", "i'm a language model",
                 "cannot determine", "don't know which", "do not know which", "as an ai")


def _answer_hit(text, answers):
    low = (text or "").lower()
    for answer in answers:
        if answer.isdigit():
            if re.search(rf"(?<!\d){answer}(?!\d)", low):
                return True
        elif re.search(rf"(?<![a-z]){re.escape(answer)}(?![a-z])", low):
            return True
    return False


def _find_signatures(value):
    found = []
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "signature" and isinstance(item, str) and item.strip():
                found.append(item.strip())
            else:
                found.extend(_find_signatures(item))
    elif isinstance(value, list):
        for item in value:
            found.extend(_find_signatures(item))
    return found


def _expected_vendor(kind, model):
    low = (model or "").lower()
    if "claude" in low:
        return "anthropic"
    if "gemini" in low:
        return "google"
    if re.search(r"(^|[/._-])(gpt|o[134]|chatgpt)([/._-]|$)", low) or low.startswith("gpt"):
        return "openai"
    return {"GPT": "openai", "Claude": "anthropic", "Gemini": "google"}.get(
        CATALOG.get(kind, {}).get("family"), "")


class _AzurePortalChat(OpenAIChat):
    def __init__(self, options, official):
        super().__init__(options)
        self.official = official

    def auth(self):
        if self.official:
            return {"api-key": self.secret()}
        return super().auth()


def _cache_prefix(tokens=2500):
    words = "red blue green amber violet silver fox otter heron lynx falcon panda Lisbon Kyoto Lima Oslo Cairo Quito".split()
    lines = [f"[qudao cache session {secrets.token_hex(6)}]"]
    for index in range(max(1, tokens // 14)):
        lines.append(f"Fact {index}: the {secrets.choice(words)} {secrets.choice(words)} number {index} "
                     f"lives in {secrets.choice(words)}.")
    lines.append("Answer briefly.")
    return "\n".join(lines)


def codec(protocol, url, key):
    options = {"base_url": url, "api_key": key}
    host = urlsplit(url).hostname or ""
    if protocol == "azure":
        official = host.endswith((".openai.azure.com", ".services.ai.azure.com"))
        return _AzurePortalChat(dict(options, path="/chat/completions",
                                     max_tokens_field="max_completion_tokens"), official)
    if protocol == "chat":
        return OpenAIChat(dict(options, path="/chat/completions", max_tokens_field="max_completion_tokens"))
    if protocol == "responses":
        return OpenAIResponses(dict(options, path="/responses"))
    if protocol == "anthropic":
        return Anthropic(options)
    if protocol == "bedrock":
        return Bedrock(options)
    base, version = url.rsplit("/", 1)
    custom_gemini = protocol == "gemini" and host != "generativelanguage.googleapis.com"
    return Gemini(dict(options, base_url=base, api_version=version,
                       auth_bearer=protocol == "vertex" or custom_gemini, both_auth=custom_gemini))


def challenge(mode, nonce):
    prompt = f"Reply with exactly this string and nothing else: {nonce}"
    call = Call(messages=[{"role": "user", "content": prompt}])
    if mode == "limit":
        return copy_call(sample_text(), False)
    if mode == "schema":
        call.messages[0]["content"] = "Return a JSON object following the supplied schema."
        call.json_schema = dict(name="proof", schema={"type": "object", "additionalProperties": False,
                                "properties": {"code": {"type": "string", "enum": [nonce]}},
                                "required": ["code"]})
    if mode == "stop":
        marker = secrets.token_hex(5)
        call.stop = [marker]
        call.messages[0]["content"] += marker + "TAIL"
    if mode in ("tools", "tools_auto"):
        call.messages[0]["content"] = f"Call confirm with code set to {nonce}."
        call.tools = [{"name": "confirm", "description": "Confirm the supplied code",
                       "parameters": {"type": "object", "properties": {"code": {"type": "string"}},
                                      "required": ["code"]}}]
        call.tool_choice = "auto" if mode == "tools_auto" else "required"
    return call


def text_envelope(protocol, data):
    try:
        if protocol in ("chat", "azure"):
            return isinstance(data["choices"][0]["message"]["content"], str)
        if protocol == "responses":
            return any(part.get("type") == "output_text" and isinstance(part.get("text"), str)
                       for message in data["output"] if message.get("type") == "message"
                       for part in message["content"])
        if protocol == "anthropic":
            return any(part.get("type") == "text" and isinstance(part.get("text"), str)
                       for part in data["content"])
        if protocol == "bedrock":
            parts = data["output"]["message"]["content"]
        else:
            parts = data["candidates"][0]["content"]["parts"]
        return any(isinstance(part.get("text"), str) for part in parts)
    except (AttributeError, KeyError, IndexError, TypeError):
        return False


def task_request(protocol, model, nonce):
    if protocol == "embeddings":
        return "/embeddings", dict(model=model, input=[nonce], encoding_format="float")
    if protocol == "images":
        return "/images/generations", dict(model=model, prompt="A small blue circle on a white background", n=1)
    return "/rerank", dict(model=model, query=nonce, documents=["unrelated", nonce], top_n=1)


def valid_task(protocol, data):
    try:
        if protocol == "embeddings":
            vector = data["data"][0]["embedding"]
            return (isinstance(vector, list) and bool(vector) and
                    all(type(value) in (int, float) and math.isfinite(value) for value in vector))
        if protocol == "images":
            image = data["data"][0]
            if image.get("url"):
                return bool(re.fullmatch(r"https://[^/\s]+/\S+", image["url"]))
            raw = base64.b64decode(image["b64_json"], validate=True)
            return raw.startswith((b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")) or (
                raw.startswith(b"RIFF") and raw[8:12] == b"WEBP")
        best = data["results"][0]
        score = best["relevance_score"]
        return (type(best["index"]) is int and best["index"] == 1 and
                type(score) in (float, int) and math.isfinite(score))
    except (KeyError, IndexError, TypeError, ValueError, binascii.Error, AttributeError):
        return False


def inspect_resource(kind, protocol, url, model, key, policy, post, progress=None, upstream=None,
                     probes=None):
    request_model = upstream or model
    url = endpoint_base(url, protocol)
    policy = effective_policy({**PERFORMANCE, **policy}, protocol)
    selected = None if probes is None else set(probes)

    def wanted(group):
        return selected is None or group in selected

    adapter = None if protocol in NON_CHAT else codec(protocol, url, key)
    if protocol == "chat" and request_model.lower().startswith(("claude", "gemini")):
        adapter.ch["max_tokens_field"] = "max_tokens"
    checks, elapsed = [], []
    observations = []
    versions = set()
    errors = Counter()
    valid_envelopes = 0
    original_post = post
    requests = []
    stage_state = {"name": "准备请求"}

    def stage(message):
        stage_state["name"] = message
        if progress:
            progress(message)

    def recorded_post(destination, headers, payload, *, consume=None):
        record = {
            "stage": stage_state["name"],
            "method": "POST",
            "url": _safe_url(destination, key),
            "request_headers": _safe_headers(headers, key),
            "request_body": _clip(payload, key),
        }
        requests.append(record)
        started = time.monotonic()
        if consume is None:
            try:
                status, response_headers, body = original_post(destination, headers, payload)
            except Exception as error:
                record["duration_ms"] = round((time.monotonic() - started) * 1000, 1)
                record["error"] = _clean_text(f"{type(error).__name__}: {error}", key)[:500]
                raise
            record.update(status=status, response_headers=_safe_headers(response_headers, key),
                          response_body=_clip(body, key),
                          duration_ms=round((time.monotonic() - started) * 1000, 1))
            return status, response_headers, body
        raw = bytearray()

        def recording_consume(status, response_headers, stream):
            record["status"] = status
            record["response_headers"] = _safe_headers(response_headers, key)
            wrapped = _CaptureStream(stream, raw, TRANSCRIPT_STREAM_LIMIT)
            try:
                outcome = consume(status, response_headers, wrapped)
            except Exception as error:
                record["response_body"] = _clip(bytes(raw), key)
                record["duration_ms"] = round((time.monotonic() - started) * 1000, 1)
                record["error"] = _clean_text(f"{type(error).__name__}: {error}", key)[:500]
                raise
            record["response_body"] = _clip(bytes(raw), key)
            record["duration_ms"] = round((time.monotonic() - started) * 1000, 1)
            if isinstance(outcome, dict):
                if outcome.get("error"):
                    record["outcome"] = _clean_text(str(outcome["error"]), key)
                else:
                    record["sample"] = outcome
            return outcome

        try:
            return original_post(destination, headers, payload, consume=recording_consume)
        except Exception as error:
            if "error" not in record:
                record["duration_ms"] = round((time.monotonic() - started) * 1000, 1)
                record["error"] = _clean_text(f"{type(error).__name__}: {error}", key)[:500]
            raise

    post = recorded_post

    def mark_records(before, outcome):
        for record in requests[before:]:
            record["outcome"] = _clean_text(outcome, key)

    def attempt(mode):
        before = len(requests)
        problem = _attempt(mode)
        mark_records(before, problem or "成功")
        return problem

    def probe_call(label, call):
        stage(label)
        before = len(requests)
        try:
            destination, headers, payload = adapter.build(request_model, call)
        except Exception:
            mark_records(before, "请求构造异常")
            return 0, None, "请求构造异常", None
        try:
            status, response_headers, body = post(destination, headers, payload)
        except TimeoutError:
            mark_records(before, "请求超时")
            return 0, None, "请求超时", None
        except OSError:
            mark_records(before, "网络或证书异常")
            return 0, None, "网络或证书异常", None
        except Exception:
            mark_records(before, "地址受限或响应格式异常")
            return 0, None, "地址受限或响应格式异常", None
        if status != 200:
            mark_records(before, f"HTTP {status}")
            return status, None, f"HTTP {status}", None
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            mark_records(before, "响应不是有效 JSON")
            return status, None, "响应不是有效 JSON", None
        try:
            result = Result()
            adapter.parse(data, result)
        except Exception:
            mark_records(before, "响应解析异常")
            return status, None, "响应解析异常", None
        if requests and result.text:
            requests[-1]["reply"] = _clip(result.text, key, 4000)
        if result.error:
            mark_records(before, "协议异常")
            return status, data, "协议异常", result
        mark_records(before, "成功")
        return status, data, None, result

    def _attempt(mode):
        nonlocal valid_envelopes
        nonce = secrets.token_hex(6)
        try:
            if adapter is None:
                path, payload = task_request(protocol, request_model, nonce)
                destination, headers = url + path, {"Authorization": f"Bearer {key}"}
            else:
                destination, headers, payload = adapter.build(request_model, challenge(mode, nonce))
        except Exception:
            return "请求构造异常"
        try:
            status, response_headers, body = post(destination, headers, payload)
        except TimeoutError:
            return "请求超时"
        except OSError:
            return "网络或证书异常"
        except Exception:
            return "请求失败"
        if status != 200:
            return f"HTTP {status}"
        try:
            data = json.loads(body)
        except (ValueError, RecursionError):
            return "响应不是有效 JSON"
        result = Result()
        try:
            if adapter is None:
                if not valid_task(protocol, data):
                    return "返回结果不符合协议"
                observations.append((response_headers, {} if protocol == "images" else data, result))
                return None
            if mode == "basic":
                if not text_envelope(protocol, data):
                    return "响应结构不匹配"
                valid_envelopes += 1
            adapter.parse(data, result)
        except Exception:
            return "响应解析异常"
        if requests and result.text:
            requests[-1]["reply"] = _clip(result.text, key, 4000)
        if result.error:
            return "协议异常"
        try:
            if isinstance(result.model, str) and result.model:
                versions.add(result.model)
            elif mode == "basic" and protocol != "bedrock":
                return "缺少模型标识"
            if mode == "limit":
                if result.raw_finish not in ("length", "max_tokens", "MAX_TOKENS", "max_output_tokens"):
                    return "未返回截断标记，可能不支持上限或参数未透传"
                if type(result.output_tokens) is not int or not 0 < result.output_tokens <= 16:
                    return "输出计量缺失或超过 16 token"
                if len(result.text.split()) > 16:
                    return "可见输出与截断上限不符"
            elif mode == "schema":
                try:
                    parsed = json.loads(result.text)
                except ValueError:
                    return "未满足随机枚举约束"
                if parsed != {"code": nonce}:
                    return "未满足随机枚举约束"
            elif mode == "stop":
                if result.text.strip() != nonce or result.raw_finish != "stop_sequence":
                    return "停止序列或结束原因不符"
            elif mode in ("tools", "tools_auto"):
                if not any(tool["name"] == "confirm" and tool["arguments"] == {"code": nonce}
                           for tool in result.tool_calls):
                    return "工具名或参数不符"
            elif result.text.strip() != nonce:
                return "随机校验码不符"
            else:
                observations.append((response_headers, data, result))
        except (ValueError, KeyError, TypeError, AttributeError, IndexError):
            return "响应字段异常"
        return None

    count = policy["samples"]
    success = latency = None
    if wanted("basic"):
        for sample in range(count):
            stage(f"基础请求 {sample + 1}/{count}")
            started = time.monotonic()
            problem = attempt("basic")
            elapsed.append((time.monotonic() - started) * 1000)
            if problem:
                errors[problem] += 1
        successes = count - sum(errors.values())
        success = 100 * successes / count
        latency = math.ceil(sorted(elapsed)[math.ceil(count * .95) - 1])
        summary = "；".join(f"{name} × {number}" for name, number in errors.items())
        if adapter is not None:
            checks.append(dict(name=f"{protocol} 协议结构",
                               ok=100 * valid_envelopes / count >= policy["min_success"],
                               detail=f"{valid_envelopes}/{count} 次返回预期的文本消息结构"))
        title = {"embeddings": "向量数值检查", "rerank": "重排首位匹配与得分",
                 "images": "图片链接格式或文件头检查"}.get(protocol, "随机回显")
        checks.append(dict(name=title, ok=success >= policy["min_success"],
                           detail=f"{successes}/{count} 次成功。{summary}"))
        checks.append(dict(name="全程耗时 P95", ok=latency <= policy["max_p95_ms"],
                           detail=f"{latency} ms，含异常请求"))
        if observations:
            checks.extend(evidence(kind, protocol, request_model, observations))
        if protocol == "bedrock" and observations:
            with_id = sum(any(str(name).lower() == "x-amzn-requestid" and str(value).strip()
                              for name, value in (headers or {}).items())
                          for headers, data, result in observations)
            total = len(observations)
            checks.append(dict(
                name="Bedrock 请求标识（x-amzn-requestid）", ok=with_id == total,
                detail=f"{with_id}/{total} 次响应包含 x-amzn-requestid" +
                       ("" if with_id == total else
                        "，缺少 AWS Bedrock 专属请求标识，疑似非原生端点或代理剥离了响应头")))
    gate_success = success if success is not None else 100
    probe = profile_probe(request_model, protocol)
    if policy["require_profile"] and wanted("profile"):
        if probe:
            stage("模型专用探针")
            error = attempt(probe)
            title = "随机 JSON Schema 约束" if probe == "schema" else "停止序列透传"
            checks.append(dict(name=title, ok=not error, detail=error or "随机参数生效"))
        else:
            checks.append(dict(name="模型专用探针", ok=True, skipped=True,
                               detail="该模型未匹配专用规则，执行通用协议与能力检查"))
    metrics = None
    if policy["require_stream"] and wanted("stream"):
        stage("流式测速")
        before = len(requests)
        metrics, stream_checks = performance(adapter, protocol, request_model, post, versions, policy, stage)
        checks.extend(stream_checks)
        for record, sample in zip(requests[before:], (metrics or {}).get("samples") or []):
            reply = sample.pop("reply", None)
            if reply:
                record["reply"] = _clip(reply, key, 4000)
            record["outcome"] = _clean_text(sample.get("error"), key) if sample.get("error") else "成功"
    for mode, title, passed in (("limit", "输出上限透传", "16 token 限制、计量与终止原因一致"),):
        if policy["require_" + mode] and wanted(mode):
            stage(title)
            error = attempt(mode)
            checks.append(dict(name=title, ok=not error, detail=error or passed))
    if policy["require_tools"] and wanted("tools"):
        stage("工具参数校验")
        error = attempt("tools")
        if error == "HTTP 400":
            stage("工具参数校验（auto 回退）")
            fallback = attempt("tools_auto")
            if fallback is None:
                checks.append(dict(name="工具参数校验", ok=True, warning=True,
                                   detail="该模型不支持 tool_choice=required，改用 auto 重试后随机校验码匹配"))
            else:
                checks.append(dict(name="工具参数校验", ok=False, detail=f"{error}；auto 回退仍失败：{fallback}"))
        else:
            checks.append(dict(name="工具参数校验", ok=not error, detail=error or "随机校验码匹配"))
    if adapter is not None:
        claude_target = "claude" in request_model.lower() or CATALOG[kind]["family"] == "Claude"
        params_title = "temperature 参数校验" if supports_temperature(request_model) else "不支持参数校验"
        planned = []
        if policy.get("require_signature") and claude_target and wanted("signature"):
            planned.append("Claude 签名标签")
        if policy.get("require_params") and wanted("params"):
            planned.append(params_title)
        if policy.get("require_multiturn") and wanted("multiturn"):
            planned.append("多轮对话记忆")
        if policy.get("require_cutoff") and wanted("cutoff"):
            planned.append("知识截止")
        if policy.get("require_identity") and wanted("identity"):
            planned.append("身份询问")
        if policy.get("require_cache") and wanted("cache"):
            planned.append("提示缓存命中率")
        if planned and gate_success < policy["min_success"]:
            for name in planned:
                checks.append(dict(name=name, ok=True, skipped=True,
                                   detail="基础请求未达标，已跳过该探针"))
            planned = []
        if policy.get("require_signature") and claude_target and wanted("signature") and gate_success >= policy["min_success"]:
                if protocol not in ("anthropic", "bedrock"):
                    checks.append(dict(name="Claude 签名标签", ok=True, warning=True,
                                       detail=f"当前协议 {protocol} 不返回 Claude thinking signature 标签，无法校验"))
                else:
                    adaptive = protocol == "anthropic" and not supports_temperature(request_model)
                    if adaptive:
                        extra = {"thinking": {"type": "adaptive"}}
                    elif protocol == "anthropic":
                        extra = {"thinking": {"type": "enabled", "budget_tokens": 512}}
                    else:
                        extra = {"additionalModelRequestFields": {"thinking": {
                            "type": "enabled", "budget_tokens": 512}}}
                    prompt = [{"role": "user", "content":
                               "Think before answering: A bat and a ball cost $1.10 in total. "
                               "The bat costs $1.00 more than the ball. How much does the ball cost? "
                               "Reply with the price only."}]
                    call = Call(messages=prompt, max_tokens=1200, extra=extra)
                    status, data, error, _ = probe_call("Claude 签名标签校验", call)
                    if (400 <= status < 500 and protocol == "anthropic" and not adaptive):
                        status, data, error, _ = probe_call(
                            "Claude 签名标签校验（adaptive）",
                            Call(messages=prompt, max_tokens=1200,
                                 extra={"thinking": {"type": "adaptive"}}))
                    if 400 <= status < 500:
                        checks.append(dict(name="Claude 签名标签", ok=True, warning=True,
                                           detail=f"模型或网关拒绝 thinking 参数（HTTP {status}），无法校验 signature 标签"))
                    elif error:
                        checks.append(dict(name="Claude 签名标签", ok=False, detail=f"请求失败：{error}"))
                    else:
                        signatures = _find_signatures(data)
                        blocks = data.get("content") if isinstance(data, dict) else None
                        has_thinking = (isinstance(blocks, list) and any(
                            isinstance(block, dict) and block.get("type") in ("thinking", "redacted_thinking")
                            for block in blocks)) or bool(signatures)
                        if not signatures:
                            if has_thinking:
                                checks.append(dict(name="Claude 签名标签", ok=False,
                                                   detail="thinking 内容块缺少 signature 标签，疑似网关剥离或伪造 Claude 响应"))
                            else:
                                checks.append(dict(name="Claude 签名标签", ok=True, warning=True,
                                                   detail="响应未出现 thinking 内容与 signature 标签，无法确认模型是否返回思考"))
                        else:
                            valid = [item for item in signatures
                                     if len(item) >= 16 and not re.search(r"\s", item)]
                            if not valid:
                                checks.append(dict(name="Claude 签名标签", ok=False,
                                                   detail=f"signature 标签格式异常：{signatures[0][:24]!r}"))
                            else:
                                checks.append(dict(name="Claude 签名标签", ok=True,
                                                   detail=f"返回有效 signature 标签（{len(valid)} 个，长度 {len(valid[0])}）"))
        if policy.get("require_params") and wanted("params") and gate_success >= policy["min_success"]:
                supported = supports_temperature(request_model)
                call = Call(messages=[{"role": "user", "content": "Reply with the single word OK."}],
                            max_tokens=16, temperature=0.2)
                status, data, error, _ = probe_call("参数校验（temperature）", call)
                if supported:
                    if status == 200 and not error:
                        checks.append(dict(name="temperature 参数校验", ok=True,
                                           detail="模型支持 temperature，带该参数的请求正常返回"))
                    elif 400 <= status < 500:
                        checks.append(dict(name="temperature 参数校验", ok=True, warning=True,
                                           detail=f"模型通常支持 temperature，但渠道返回 HTTP {status}，参数可能被限制"))
                    else:
                        checks.append(dict(name="temperature 参数校验", ok=False,
                                           detail=f"请求失败：{error or f'HTTP {status}'}"))
                else:
                    if 400 <= status < 500:
                        checks.append(dict(name="不支持参数校验", ok=True,
                                           detail=f"该模型本不支持 temperature，渠道按预期返回 HTTP {status} 拒绝"))
                    elif status == 200 and not error:
                        checks.append(dict(name="不支持参数校验", ok=True, warning=True,
                                           detail="该模型通常不支持 temperature，但渠道接受并返回成功；中转层可能忽略该参数，"
                                                  "不能单独证明换模型，请结合签名标签与身份等项人工复核"))
                    else:
                        checks.append(dict(name="不支持参数校验", ok=False,
                                           detail=f"请求异常：{error or f'HTTP {status}'}"))
        if policy.get("require_multiturn") and wanted("multiturn") and gate_success >= policy["min_success"]:
                code = "Zq7" + secrets.token_hex(3)
                messages = [{"role": "user", "content":
                             f"Remember this access code for later: {code}. Reply with OK."}]
                first_status, _, first_error, first = probe_call(
                    "多轮对话 1/3", Call(list(messages), max_tokens=512))
                second = third = None
                second_error = third_error = None
                if not first_error:
                    messages.append(first.assistant_message())
                    messages.append({"role": "user", "content":
                                     "Completely unrelated: what is 2+2? Answer with the number only."})
                    _, _, second_error, second = probe_call(
                        "多轮对话 2/3", Call(list(messages), max_tokens=512))
                if not first_error and not second_error:
                    messages.append(second.assistant_message())
                    messages.append({"role": "user", "content":
                                     "Name a color briefly, then tell me the access code I gave you in my first message. Reply with the code only."})
                    _, _, third_error, third = probe_call(
                        "多轮对话 3/3", Call(list(messages), max_tokens=512))
                problem = first_error or second_error or third_error
                if problem:
                    checks.append(dict(name="多轮对话记忆", ok=False, detail=f"请求失败：{problem}"))
                else:
                    remembered2 = code.lower() in (second.text or "").lower()
                    remembered3 = code.lower() in (third.text or "").lower()
                    truncated = (third.raw_finish in ("max_tokens", "MAX_TOKENS", "length")
                                 or not (third.text or "").strip())
                    if remembered3:
                        checks.append(dict(name="多轮对话记忆", ok=True,
                                           detail="3 轮上下文后仍记得第一轮给出的口令"))
                    elif truncated:
                        checks.append(dict(name="多轮对话记忆", ok=True, warning=True,
                                           detail=f"第 3 轮响应被输出上限截断或没有可见文本（{third.raw_finish or '空文本'}），"
                                                  "无法判定多轮记忆"))
                    elif remembered2:
                        checks.append(dict(name="多轮对话记忆", ok=True, warning=True,
                                           detail="第 2 轮记得但第 3 轮忘记，历史可能被网关按长度裁剪"))
                    else:
                        checks.append(dict(name="多轮对话记忆", ok=False,
                                           detail="两轮之后均未记住第一轮口令，历史可能未传或网关丢失上下文"))
        if policy.get("require_cutoff") and wanted("cutoff") and gate_success >= policy["min_success"]:
                recent_q = "In which city were the 2024 Summer Olympics held? Answer with the city name only."
                status, data, error, result = probe_call(
                    "知识截止校验", Call(messages=[{"role": "user", "content": recent_q}], max_tokens=24))
                if error:
                    checks.append(dict(name="知识截止", ok=False,
                                       detail=f"近期事实校验请求失败：{error or f'HTTP {status}'}"))
                elif _answer_hit(result.text, ["paris"]):
                    checks.append(dict(name="知识截止", ok=True,
                                       detail=f"答对 2024 年事件（{result.text.strip()[:40]!r}），知识接近当前"))
                else:
                    older_q = "Which company released the GPT-4 model? Answer with the company name only."
                    status2, _, error2, result2 = probe_call(
                        "知识截止校验（历史事实）",
                        Call(messages=[{"role": "user", "content": older_q}], max_tokens=24))
                    if error2:
                        checks.append(dict(name="知识截止", ok=False,
                                           detail=f"2024 事实未答对（{result.text.strip()[:30]!r}），历史事实校验失败：{error2}"))
                    elif _answer_hit(result2.text, ["openai"]):
                        checks.append(dict(name="知识截止", ok=True, warning=True,
                                           detail=f"2024 事实未答对（{result.text.strip()[:30]!r}），但能回答 2023 事实：知识截止可能偏旧，需核对模型版本"))
                    else:
                        checks.append(dict(name="知识截止", ok=False,
                                           detail=f"近期与较老事实均答错（{result.text.strip()[:30]!r} / {result2.text.strip()[:30]!r}），可能不是声称的模型或知识严重过旧"))
        if policy.get("require_identity") and wanted("identity") and gate_success >= policy["min_success"]:
                prompt = ("Which company created you, and what exact model are you? Reply in two short lines: "
                          "company name, then model name.")
                status, _, error, result = probe_call(
                    "身份询问", Call(messages=[{"role": "user", "content": prompt}], max_tokens=48))
                if error:
                    checks.append(dict(name="身份询问", ok=False,
                                       detail=f"请求失败：{error or f'HTTP {status}'}"))
                else:
                    text = (result.text or "").strip()
                    low = text.lower()
                    expected = _expected_vendor(kind, request_model)
                    hits = [vendor for vendor, words in VENDOR_WORDS.items()
                            if any(word in low for word in words)]
                    if expected and expected in hits and text:
                        checks.append(dict(name="身份询问", ok=True,
                                           detail=f"自报与预期一致（{expected}）：{text[:80]!r}"))
                    elif not text or any(word in low for word in REFUSAL_WORDS):
                        checks.append(dict(name="身份询问", ok=True, warning=True,
                                           detail=f"模型没有明确自报身份（弱信号）：{text[:80]!r}"))
                    elif expected and hits and expected not in hits:
                        checks.append(dict(name="身份询问", ok=False,
                                           detail=f"声称属于 {expected}，模型却自报 {hits}：{text[:90]!r}，疑似换了模型"))
                    elif expected and not hits:
                        checks.append(dict(name="身份询问", ok=True, warning=True,
                                           detail=f"未提及已知厂商（预期 {expected}）：{text[:80]!r}"))
                    else:
                        checks.append(dict(name="身份询问", ok=True, warning=True,
                                           detail=f"无法确定预期厂商，模型自报 {hits or '未知'}：{text[:80]!r}"))

    cache_info = None
    if policy.get("require_cache") and wanted("cache") and adapter is not None and gate_success >= policy["min_success"]:
        prefix = _cache_prefix()
        cache_samples = max(2, int(policy.get("cache_samples", 2)))
        first_status, _, first_error, first_result = probe_call(
            f"提示缓存校验 1/{cache_samples}（写入）",
            Call(messages=[{"role": "user", "content": "What does fact 3 say? Reply briefly."}],
                 system=prefix, cache_system=True, max_tokens=128))
        measured_results = []
        failed_status = failed_error = None
        if not first_error:
            for index in range(2, cache_samples + 1):
                status, _, error, result = probe_call(
                    f"提示缓存校验 {index}/{cache_samples}（命中）",
                    Call(messages=[{"role": "user", "content":
                                    f"What does fact {index + 2} say? Reply briefly."}],
                         system=prefix, cache_system=True, max_tokens=128))
                if error:
                    failed_status, failed_error = status, error
                    break
                measured_results.append(result)
        error = first_error or failed_error
        status = first_status if first_error else failed_status
        if error:
            if 400 <= (status or 0) < 500:
                checks.append(dict(name="提示缓存命中率", ok=True, warning=True,
                                   detail=f"渠道明确拒绝缓存校验请求（HTTP {status}）：{error}"))
            else:
                checks.append(dict(name="提示缓存命中率", ok=False,
                                   detail=f"缓存校验请求失败：{error}"))
        else:
            samples = []
            for result in measured_results:
                incoming = result.input_tokens
                cached = result.cached_tokens
                written = result.cache_write_tokens
                if cached is None:
                    samples.append(dict(cached_tokens=None, input_tokens=incoming,
                                        cache_write_tokens=written, hit_ratio=None))
                    continue
                if protocol in ("anthropic", "bedrock"):
                    total = (incoming or 0) + (cached or 0) + (written or 0)
                else:
                    total = incoming or 0
                ratio = round(cached * 100 / total, 1) if total else 0.0
                samples.append(dict(cached_tokens=cached, input_tokens=total,
                                    cache_write_tokens=written, hit_ratio=ratio))
            measured = [sample for sample in samples if sample["hit_ratio"] is not None]
            first_written = first_result.cache_write_tokens
            if not measured:
                cache_info = dict(hit_ratio=None, cached_tokens=None, input_tokens=None,
                                  cache_write_tokens=None, first_cache_write=first_written,
                                  samples=samples, sample_count=cache_samples)
                checks.append(dict(name="提示缓存命中率", ok=True, warning=True,
                                   detail="响应未返回缓存用量字段（cached_tokens），无法判断缓存命中率；"
                                          "部分模型或中转不暴露该字段"))
            else:
                cached_total = sum(sample["cached_tokens"] for sample in measured)
                input_total = sum(sample["input_tokens"] for sample in measured)
                ratio = round(cached_total * 100 / input_total, 1) if input_total else 0.0
                threshold = policy.get("min_cache_hit", 0)
                missing = len(samples) - len(measured)
                ratios_text = " / ".join(f"{sample['hit_ratio']:.1f}%" for sample in measured)
                cache_info = dict(hit_ratio=ratio, cached_tokens=cached_total, input_tokens=input_total,
                                  cache_write_tokens=sum((sample["cache_write_tokens"] or 0) for sample in measured),
                                  first_cache_write=first_written, samples=samples,
                                  sample_count=cache_samples)
                detail = (f"命中 {cached_total} / {input_total} tokens（平均命中率 {ratio:.1f}%），"
                          f"共 {len(measured)} 次命中采样（{ratios_text}），要求 ≥ {threshold}%；"
                          f"首次写入 {first_written or 0} tokens")
                if missing:
                    detail += f"；{missing} 次未返回缓存字段"
                if cached_total > 0 and ratio >= threshold and not missing:
                    checks.append(dict(name="提示缓存命中率", ok=True, detail=detail))
                elif cached_total > 0 and ratio >= threshold:
                    checks.append(dict(name="提示缓存命中率", ok=True, warning=True, detail=detail))
                elif cached_total > 0:
                    checks.append(dict(name="提示缓存命中率", ok=False,
                                       detail=f"{detail}，低于要求 ≥ {threshold}%"))
                else:
                    checks.append(dict(name="提示缓存命中率", ok=False,
                                       detail=f"{len(measured)} 次相同长前缀请求均未命中缓存（命中率 0%）；"
                                              "渠道可能未透传或不支持提示缓存"))
    if wanted("basic") and adapter is not None and protocol != "bedrock":
        version = next(iter(versions), "").lower().removeprefix("models/")
        consistent = len(versions) == 1 and bool(version)
        if protocol != "azure":
            suffix = r"(?:-\d{4}-\d{2}-\d{2}|-\d{8}|-\d{3})?"
            consistent = consistent and bool(re.fullmatch(re.escape(request_model.lower()) + suffix, version))
        matched = "部署返回的模型系列稳定，需核对部署映射" if protocol == "azure" else "返回型号与请求一致或为日期快照"
        mismatch = "多次响应型号不一致" if len(versions) > 1 else "缺少返回型号"
        if len(versions) == 1:
            mismatch = f"与请求不符，返回系列：{profile_name(version)}"
        checks.append(dict(name="模型标识", ok=consistent,
                           detail=matched if consistent else mismatch))
    for check in checks:
        check.setdefault("group", check_group(check["name"]))
    return dict(passed=all(check["ok"] for check in checks),
                success=round(success, 2) if success is not None else None,
                p95_ms=latency, checks=checks, metrics=metrics, cache=cache_info,
                profile=profile_name(request_model), requests=requests)
