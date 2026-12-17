"""调度：渠道 x 模型 展开成测试目标，逐个跑探针，记录每次请求，汇总评分。"""
from __future__ import annotations

import copy
import datetime
import json
import os
import threading
import time
import traceback
from concurrent.futures import ThreadPoolExecutor

from .adapters import make_adapter
from .core import ERROR, Call, Check, Result
from .probes import DEFAULT_ORDER, PROBES

CATEGORIES = {  # 类别: (中文名, 默认权重)
    "availability": ("可用性", 25),
    "params": ("参数保真", 20),
    "tools": ("工具调用", 15),
    "protocol": ("协议兼容", 15),
    "latency": ("性能", 15),
    "billing": ("计费与缓存", 5),
    "identity": ("模型真实性", 5),
    "provider": ("上游归属", 0),  # 只做识别展示，不参与评分
}
SECRET_HEADERS = {"authorization", "x-api-key", "api-key", "x-goog-api-key", "x-amz-security-token"}


class Recorder:
    """线程安全地把每次请求写成一行 JSONL。"""

    def __init__(self, path: str, keep_body_chars: int = 4000):
        self.f = open(path, "w", encoding="utf-8")  # 每次运行覆盖，避免复用目录时混入旧记录
        self.lock = threading.Lock()
        self.keep = keep_body_chars

    def write(self, rec: dict):
        line = json.dumps(rec, ensure_ascii=False, default=str)
        with self.lock:
            self.f.write(line + "\n")
            self.f.flush()

    def close(self):
        self.f.close()


def _clip(obj, n):
    s = json.dumps(obj, ensure_ascii=False, default=str)
    return obj if len(s) <= n else s[:n] + f"...(+{len(s) - n} chars)"


def _mask_headers(headers: dict) -> dict:
    out = {}
    for k, v in headers.items():
        low = k.lower()
        hidden = low in SECRET_HEADERS or any(w in low for w in ("key", "token", "secret", "authorization", "cookie"))
        out[k] = "***" if hidden else v
    return out


class Ctx:
    def __init__(self, cfg: dict, channel: dict, model_cfg: dict, recorder: Recorder):
        self.cfg, self.channel, self.model_cfg, self.rec = cfg, channel, model_cfg, recorder
        self.model = model_cfg["name"]
        self.adapter = make_adapter(channel)
        self.timeout = float(model_cfg.get("timeout", channel.get("timeout", cfg.get("timeout", 120))))
        self.max_tokens = int(model_cfg.get("max_tokens", channel.get("max_tokens", cfg.get("max_tokens", 1024))))
        self.thresholds = {**cfg.get("thresholds", {}), **channel.get("thresholds", {}), **model_cfg.get("thresholds", {})}
        self.target = f"{channel['name']} / {self.model}"

    def call(self, case: str, call: Call, model: str | None = None, channel_override: dict | None = None) -> Result:
        adapter = self.adapter if not channel_override else make_adapter({**self.channel, **channel_override})
        # 模型配置里的 extra_body 优先级最高：用户显式配置的思考参数等不会被探针默认值覆盖
        call.extra = {**call.extra, **self.model_cfg.get("extra_body", {})}
        url, headers, body = adapter.build(model or self.model, call)
        return self._send(case, adapter, url, headers, body, call.stream)

    def raw(self, case: str, url: str, headers: dict, body) -> Result:
        return self._send(case, self.adapter, url, headers, body, False)

    def _send(self, case, adapter, url, headers, body, stream) -> Result:
        r = adapter.send(url, headers, body, stream, self.timeout)
        self.rec.write({
            "ts": datetime.datetime.now().astimezone().isoformat(timespec="milliseconds"),
            "channel": self.channel["name"], "protocol": adapter.protocol, "model": self.model, "case": case,
            "url": url.split("?")[0], "stream": stream,
            "request_headers": _mask_headers(adapter.request_headers(headers)),
            "request_body": _clip(body, self.rec.keep),
            "status": r.status, "ok": r.ok, "error": r.error, "request_id": r.request_id,
            "response_model": r.model, "first_byte": r.first_byte, "ttft": r.ttft, "total": round(r.total, 4),
            "chunks": r.chunks, "stream_span": r.stream_span, "finish_reason": r.raw_finish,
            "input_tokens": r.input_tokens, "output_tokens": r.output_tokens,
            "cached_tokens": r.cached_tokens, "cache_write_tokens": r.cache_write_tokens,
            "reasoning_tokens": r.reasoning_tokens,
            "text": r.text[:1000], "reasoning_chars": len(r.reasoning), "tool_calls": r.tool_calls,
            "response_headers": {k: v for k, v in r.headers.items() if k not in ("set-cookie",)},
        })
        return r


def expand_targets(cfg: dict, only_channels=None, only_models=None):
    for ch in cfg["channels"]:
        if ch.get("enabled", True) is False or (only_channels and ch["name"] not in only_channels):
            continue
        for m in ch.get("models", []):
            mc = {"name": m} if isinstance(m, str) else dict(m)
            if only_models and mc["name"] not in only_models:
                continue
            yield ch, mc


def score_target(checks: list[dict], weights: dict) -> dict:
    cats = {}
    for cat in CATEGORIES:
        vals = [c["value"] for c in checks if c["category"] == cat and c["value"] is not None]
        errs = sum(1 for c in checks if c["category"] == cat and c["status"] == ERROR)
        vals += [0.0] * errs  # 请求异常按 0 分计入
        cats[cat] = round(100 * sum(vals) / len(vals), 1) if vals else None
    # 权重为 0 的类别（如"上游归属"）只展示不计分；只跑了这类探针时总分为 0，不能除以 0
    used = {k: w for k, v in cats.items() if v is not None and (w := weights.get(k, CATEGORIES[k][1])) > 0}
    total = round(sum(cats[k] * w for k, w in used.items()) / sum(used.values()), 1) if used else 0.0
    grade = "A" if total >= 90 else "B" if total >= 75 else "C" if total >= 60 else "D"
    if not used:
        grade = "-"  # 只跑了不计分的探针（如 upstream），不给等级，避免显示成 D
    # 硬门槛：静默丢参或成功率不足 90% 时最高 C
    hard = [c for c in checks if c["status"] == "fail" and (c["category"] == "params" or c["id"] == "load.success")]
    if hard and grade in ("A", "B"):
        grade = "C"
    risk = water_risk(checks, hard)
    return {"categories": cats, "total": total, "grade": grade, "hard_gate": bool(hard), "risk": risk}


# 掺水风险：0-100，越高越可疑。与总分不同，它只关心"是不是真模型、有没有被掺水"。
RISK_W = {
    "fingerprint.knowledge": 30,   # 标准答案答不对 = 明显不是声称的模型
    "fingerprint.consistency": 25,  # 重复输出不一致 = 模型池 / 随机路由
    "fingerprint.identity": 15,    # 自报别的厂商
    "errors.unknown_model": 15,    # 不存在的模型也返回成功
    "basic.model_echo": 8,
    "params.max_tokens": 5,
    "stream.real": 5,
    "billing.input_delta": 5,
    # v0.5 新增：这些同样直接指向"不是真模型 / 被降配"
    "cutoff.knowledge": 18,      # 知识截止过旧 = 上一代模型冒充
    "multiturn.memory": 8,       # 记不住历史 = 网关裁剪上下文
    "limits.max_tokens": 8,      # 输出上限被压低
    "limits.context": 8,         # 上下文窗口降配
    "search.real": 6,            # 假联网
}


def water_risk(checks: list[dict], hard: list[dict]) -> dict:
    """把"最容易说明渠道掺水"的检查换成 0-100 的风险分和一句话结论。"""
    hits, score = [], 0.0
    for c in checks:
        w = RISK_W.get(c["id"])
        if not w:
            continue
        if c["status"] == "fail":
            score += w
            hits.append(f"{c.get('name') or c['id']}：{(c.get('detail') or '')[:90]}")
        elif c["status"] == "warn":
            score += w * 0.5
            hits.append(f"{c.get('name') or c['id']}（弱）：{(c.get('detail') or '')[:90]}")
    score = min(100.0, round(score, 1))

    def level(v):
        return "低" if v < 25 else "中" if v < 55 else "高"

    lv = level(score)
    label = {"低": "未发现掺水迹象", "中": "存在可疑迹象，建议复测", "高": "高度可疑：疑似换模型或掺水"}[lv]
    if hard:
        label += "；且触发静默丢参硬门槛"
    return {"score": score, "level": lv, "label": label, "evidence": hits[:6]}


class RunCancelled(Exception):
    """运行被取消；已发出的请求无法撤回，但后续目标/探针不再启动。"""


def run_target(cfg, ch, mc, probes, recorder, log, on_step=None, cancelled=None) -> dict:
    ctx = Ctx(cfg, ch, mc, recorder)
    skip = set(ch.get("skip_probes", [])) | set(mc.get("skip_probes", []))
    checks: list[dict] = []
    t0 = time.time()
    for pid in probes:
        if cancelled is not None and cancelled.is_set():
            raise RunCancelled()
        if pid in skip:
            continue
        log(f"[{ctx.target}] {pid} ...")
        try:
            got = PROBES[pid](ctx).run()
            if isinstance(got, Check):   # 探针只返回单个 Check 时统一成列表
                got = [got]
        except RunCancelled:
            raise
        except Exception as e:
            got = [Check(f"{pid}.crash", f"{PROBES[pid].name}探针异常", "protocol", ERROR,
                         f"{type(e).__name__}: {e}", metrics={"trace": traceback.format_exc()[-800:]})]
        for c in got:
            checks.append(c.to_dict())
            log(f"[{ctx.target}]   {c.status.upper():5} {c.name}: {c.detail[:100]}")
        if on_step:
            on_step()
        if pid == "basic" and any(c.id == "basic.http" and c.status == "fail" for c in got) and cfg.get("stop_on_basic_fail", True):
            log(f"[{ctx.target}] 基础调用失败，跳过其余探针")
            break
    weights = {**{k: v[1] for k, v in CATEGORIES.items()}, **cfg.get("weights", {})}
    return {"channel": ch["name"], "protocol": ch.get("protocol", "openai_chat"), "model": mc["name"],
            "baseline": mc.get("baseline") or ch.get("baseline"), "elapsed_s": round(time.time() - t0, 1),
            "checks": checks, "score": score_target(checks, weights)}


def run(cfg: dict, out_dir: str, probes=None, only_channels=None, only_models=None, parallel: int = 4, log=print,
        on_progress=None, cancelled=None) -> dict:
    os.makedirs(out_dir, exist_ok=True)
    probes = probes or cfg.get("probe_order") or DEFAULT_ORDER
    unknown = [p for p in probes if p not in PROBES]
    if unknown:
        raise ValueError(f"未知探针: {unknown}，可选: {list(PROBES)}")
    recorder = Recorder(os.path.join(out_dir, "requests.jsonl"))
    targets = list(expand_targets(cfg, only_channels, only_models))
    if not targets:
        raise ValueError("没有可测的目标（检查 channels / --channel / --model）")
    # 进度：目标数 × 探针数（skip 的不计，误差只是进度条略保守）
    total_steps = max(1, len(targets) * len(probes))
    state = {"done": 0}
    lock = threading.Lock()

    def step():
        with lock:
            state["done"] += 1
            if on_progress:
                on_progress(state["done"], total_steps)

    started = datetime.datetime.now().astimezone().isoformat(timespec="seconds")
    results = []
    try:
        with ThreadPoolExecutor(max_workers=max(1, parallel)) as ex:
            futs = [ex.submit(run_target, copy.deepcopy(cfg), t[0], t[1], probes, recorder, log, step, cancelled)
                    for t in targets]
            for f in futs:
                try:
                    results.append(f.result())
                except RunCancelled:
                    pass  # 取消后已完成的照常保留，未完成的丢弃
    finally:
        recorder.close()
    summary = {"started": started, "finished": datetime.datetime.now().astimezone().isoformat(timespec="seconds"),
               "probes": probes, "categories": {k: v[0] for k, v in CATEGORIES.items()},
               "thresholds": cfg.get("thresholds", {}), "results": results}
    with open(os.path.join(out_dir, "results.json"), "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2, default=str)
    return summary
