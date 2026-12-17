"""配置体检：在真正发请求之前找出会静默失败的问题。"""
from __future__ import annotations

import os

from .adapters import ADAPTERS
from .probes import PROBES

ENV_KEYS = ("api_key_env", "access_key_env", "secret_key_env", "session_token_env")
CATEGORIES = {"availability", "params", "tools", "protocol", "latency", "billing", "identity", "provider"}


def _model(m):
    return {"name": m} if isinstance(m, str) else dict(m)


def validate_config(cfg: dict, env=None) -> list[tuple[str, str]]:
    """返回 [(level, message), ...]，level 为 error / warning。"""
    env = os.environ if env is None else env
    issues: list[tuple[str, str]] = []

    def err(msg):
        issues.append(("error", msg))

    def warn(msg):
        issues.append(("warning", msg))

    channels = cfg.get("channels")
    if not isinstance(channels, list) or not channels:
        err("配置里没有 channels")
        return issues

    names, valid_targets = set(), []
    for ch in channels:
        name = ch.get("name") or "(未命名)"
        if not ch.get("name"):
            err("有渠道缺少 name")
        elif name in names:
            err(f"重复的渠道名 {name}")
        names.add(name)

        proto = ch.get("protocol", "openai_chat")
        if proto not in ADAPTERS:
            err(f"channel {name}: 未知协议 {proto}，可选 {', '.join(ADAPTERS)}")
        proto_ok = proto in ADAPTERS
        if not ch.get("base_url") and proto != "bedrock":
            err(f"channel {name} 没有 base_url")
        if ch.get("headers") is not None and not isinstance(ch.get("headers"), dict):
            err(f"channel {name}: headers 必须是对象")

        models = ch.get("models") or []
        if not isinstance(models, list) or not models:
            err(f"channel {name} 没有模型")
            models = []
        seen_models = set()
        for m in models:
            mc = _model(m)
            mname = mc.get("name")
            if not mname:
                err(f"channel {name}: 有模型缺少 name")
                continue
            if mname in seen_models:
                err(f"channel {name}: 重复的模型 {mname}")
            seen_models.add(mname)
            if proto_ok and ch.get("base_url"):
                valid_targets.append((name, mc))

        for key in ENV_KEYS:
            var = ch.get(key)
            if var and var not in env and ch.get("enabled", True) is not False:
                warn(f"channel {name}: 环境变量 {var} 未设置（{key}）")
        if (ch.get("enabled", True) is not False and proto != "bedrock"
                and not ch.get("api_key_env") and not ch.get("api_key")):
            warn(f"channel {name}: 没有配置密钥（api_key_env 或 api_key）")
        if proto == "bedrock" and ch.get("auth", "bearer") == "sigv4":
            for key in ("access_key_env", "secret_key_env"):
                if not ch.get(key):
                    err(f"channel {name}: sigv4 鉴权缺少 {key}")

        for pid in ch.get("skip_probes", []) or []:
            if pid not in PROBES:
                err(f"channel {name}: 未知探针 {pid}（skip_probes）")

    for pid, opts in (cfg.get("probes") or {}).items():
        if pid not in PROBES:
            warn(f"probes 配置里有未知探针 {pid}，不会生效")
        elif not isinstance(opts, dict):
            err(f"probes.{pid} 必须是对象")

    for pid in cfg.get("probe_order") or []:
        if pid not in PROBES:
            err(f"probe_order 里有未知探针 {pid}")

    for cat in (cfg.get("weights") or {}):
        if cat not in CATEGORIES:
            warn(f"weights 里有未知类别 {cat}")

    targets = {f"{n} / {mc['name']}" for n, mc in valid_targets}
    for n, mc in valid_targets:
        base = mc.get("baseline")
        if base and base not in targets:
            warn(f"基线 {base} 不存在（目标 {n} / {mc['name']}）")
        for pid in mc.get("skip_probes", []) or []:
            if pid not in PROBES:
                err(f"模型 {n} / {mc['name']}: 未知探针 {pid}（skip_probes）")
    return issues


def format_issues(issues: list[tuple[str, str]]) -> str:
    errors = sum(1 for lv, _ in issues if lv == "error")
    warnings = len(issues) - errors
    lines = [f"{'错误' if lv == 'error' else '警告'}  {msg}" for lv, msg in issues]
    lines.append(f"共 {errors} 个错误、{warnings} 个警告")
    return "\n".join(lines)
