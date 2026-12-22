"""Online content timing and bounded output-control probes for the supplier portal."""

import math
import secrets
import time
from collections import Counter
from statistics import mean

from .core import Call, Result


def percentile(values, fraction):
    return sorted(values)[math.ceil(len(values) * fraction) - 1] if values else None


def sample_text():
    words = "red oak sea moon glass bird train gold stone cloud blue leaf book star sky river".split()
    return secrets.token_hex(6) + " " + " ".join(secrets.choice(words) for index in range(48))


def copy_call(target, stream):
    return Call(messages=[dict(role="user", content="Copy this entire line exactly, no commentary:\n" + target)],
                stream=stream, max_tokens=512 if stream else 16)


def measure(adapter, protocol, model, post, versions, clock=time.monotonic):
    target = sample_text()
    url, headers, payload = adapter.build(model, copy_call(target, True))

    def consume(status, metadata, stream):
        if status != 200:
            return dict(error=f"HTTP {status}")
        expected = "application/vnd.amazon.eventstream" if protocol == "bedrock" else "text/event-stream"
        if metadata.get("content-type", "").split(";")[0].strip().lower() != expected:
            return dict(error="非事件流")
        state, result, arrivals = {}, Result(), []
        for index, event in enumerate(adapter.iter_events(stream)):
            received = clock()
            if index >= 2048:
                return dict(error="事件过多")
            before = len(result.text)
            adapter.on_event(event, state, result)
            if len(result.text) > before and result.text[before:].strip():
                arrivals.append(received)
        adapter.finalize(state, result)
        if result.model and isinstance(result.model, str):
            versions.add(result.model)
        if result.error or not arrivals or result.text.split() != target.split():
            return dict(error="流式内容不完整或随机挑战不匹配")
        if result.finish_reason != "stop" or not result.raw_finish:
            return dict(error="缺少正常结束标记")
        span = arrivals[-1] - arrivals[0]
        incremental = len(arrivals) >= 2 and span >= .02
        tokens = result.output_tokens
        reasoning = result.reasoning_tokens if result.reasoning_tokens is not None else 0
        if type(tokens) is int and type(reasoning) is int and 0 <= reasoning < tokens <= 512:
            tokens -= reasoning
        else:
            tokens = None
        if tokens and not 2 <= tokens <= len(result.text.encode()):
            tokens = None
        return dict(ttft_ms=(arrivals[0] - started) * 1000, chunks=len(arrivals),
                    span_ms=span * 1000, tokens=tokens, incremental=incremental,
                    unusual_usage=tokens is not None and not 40 <= tokens <= 85,
                    tps=(tokens - 1) / span if incremental and tokens else None,
                    reply=result.text)

    started = clock()
    return post(url, headers, payload, consume=consume)


def evaluate(samples, policy):
    valid = [row for row in samples if not row.get("error")]
    times = [row["ttft_ms"] for row in valid]
    rates = [row["tps"] for row in valid if row["tps"] is not None]
    count = len(samples)
    minimum = policy["min_success"]
    success = len(valid) * 100 / count
    errors = Counter(row["error"] for row in samples if row.get("error"))
    detail = "；".join(f"{reason} × {number}" for reason, number in errors.items())
    checks = [dict(name="流式挑战成功率", ok=success >= minimum,
                   detail=f"{len(valid)}/{count} 次成功，要求 ≥ {minimum}%。{detail}")]
    incremental = sum(row["incremental"] for row in valid)
    unusual = sum(bool(row.get("unusual_usage")) for row in valid)
    measured = sum(row.get("tokens") is not None for row in valid)
    if unusual:
        checks.append(dict(name="吞吐量计量复核", ok=True, warning=True,
                           detail=f"{unusual} 次 48 词加随机码的可见用量不在经验范围 40–85 token，"
                                  "核对分词器、隐藏推理及计费记录；速度仅供参考"))
    else:
        checks.append(dict(name="吞吐量计量复核", ok=True,
                           detail=f"{measured}/{count} 次提供可计量用量，"
                                  + ("均位于经验范围 40–85 token" if measured else "无法核对用量范围")))
    if incremental < len(valid):
        checks.append(dict(name="流式分块复核", ok=True, warning=True,
                           detail=f"{len(valid)-incremental} 次单块或集中到达，可能存在网关缓冲，不能据此认定造假"))
    else:
        checks.append(dict(name="流式分块复核", ok=True,
                           detail=f"{len(valid)}/{count} 次均为多块增量到达"))
    if policy["require_incremental"]:
        checks.append(dict(name="真假流式（持续增量）", ok=incremental * 100 / count >= minimum,
                           detail=f"{incremental}/{count} 次至少两块可见文本且首末跨度 ≥ 20 ms；"
                                  "单块或集中到达疑似假流式/网关缓冲"))
    metrics = dict(stream_success=round(success, 2), measured=len(valid), requested=count,
                   throughput_samples=len(rates), samples=samples)
    for key, title, value, limit, greater in (
        ("ttft_p10_ms", "TTFT P10", percentile(times, .10), policy["max_ttft_p10_ms"], False),
        ("ttft_avg_ms", "平均首 token", mean(times) if times else None, policy["max_ttft_avg_ms"], False),
        ("ttft_p95_ms", "TTFT P95", percentile(times, .95), policy["max_ttft_p95_ms"], False),
        ("tps_p10", "输出速度 P10", percentile(rates, .10), policy["min_tps"], True),
    ):
        metrics[key] = round(value, 2) if value is not None else None
        if not limit:
            continue
        enough = not greater or len(rates) * 100 / count >= minimum
        passed = value is not None and enough and (value >= limit if greater else value <= limit)
        unit = "tok/s" if greater else "ms"
        actual = f"{value:.2f} {unit}" if value is not None else "缺少有效样本"
        detail = f"{actual}，要求 {'≥' if greater else '≤'} {limit} {unit}"
        if greater:
            covered = len(rates) * 100 / count
            detail += f"；可计量样本 {len(rates)}/{count}（{covered:.0f}%）"
            if not enough:
                detail += f"，低于最低成功率 {minimum}%，无法确认速度（需持续增量及有效 usage）"
            else:
                detail += "，需持续增量及有效 usage"
        checks.append(dict(name=title, ok=passed, detail=detail))
    metrics["tps_avg"] = round(mean(rates), 2) if rates else None
    return metrics, checks


def performance(adapter, protocol, model, post, versions, policy, report=None):
    samples = []
    for index in range(policy["stream_samples"]):
        if report:
            report(f"流式测速 {index + 1}/{policy['stream_samples']}")
        try:
            sample = measure(adapter, protocol, model, post, versions)
        except TimeoutError:
            sample = dict(error="流式超时")
        except OSError:
            sample = dict(error="网络或证书异常")
        except Exception:
            sample = dict(error="流式协议解析异常")
        samples.append(sample)
    return evaluate(samples, policy)
