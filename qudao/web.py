"""本地 Web 控制台：选配置、勾渠道、一键跑测试、看实时日志和历史报告。

只依赖标准库。默认只监听 127.0.0.1，POST 需要启动时生成的令牌，防止网页跨站触发测试。
"""
from __future__ import annotations

import base64
import hmac
import ipaddress
import json
import os
import re
import secrets
import shutil
import socket
import threading
import time
import traceback
import urllib.parse
import webbrowser
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from . import __version__, fingerprints, models as model_catalog, providers, report, runner, validate
from .probes import DEFAULT_ORDER, PROBES

RUN_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,80}$")
REPORT_FILES = {"report.html", "results.json", "requests.jsonl", "run.json", "run.log"}
# 分享链接只暴露这几项：报告本身与结果汇总。请求明细含请求体/响应头，不对外。
SHARE_FILES = {"report.html", "results.json"}
MAX_BODY = 1_000_000

# 新建配置的初始模板：够用、可直接跑，且不写任何明文密钥
CONFIG_TEMPLATE = {
    "_说明": "密钥只写环境变量名（*_env），不要把明文密钥写进文件。",
    "timeout": 120,
    "max_tokens": 1024,
    "stop_on_basic_fail": True,
    "channels": [
        {
            "name": "my-relay",
            "protocol": "openai_chat",
            "base_url": "https://relay.example.com",
            "api_key_env": "RELAY_KEY",
            "models": [
                {"name": "gpt-4o", "vision": True, "reasoning": False}
            ],
        }
    ],
}


class ApiError(Exception):
    def __init__(self, status: int, message: str, extra: dict | None = None):
        super().__init__(message)
        self.status, self.message, self.extra = status, message, extra or {}


def is_loopback(host: str) -> bool:
    if host in ("localhost", "127.0.0.1", "::1", ""):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _now() -> str:
    return datetime.now().astimezone().isoformat(timespec="milliseconds")


def _compact(summary: dict) -> list[dict]:
    out = []
    for r in summary.get("results", []):
        checks = r.get("checks", [])
        prov = next((c.get("metrics") for c in checks if c.get("id") == "provider.platform"), None)
        up = fingerprints.summary_from_checks(checks)
        if up:  # 上游指纹优先：它看的是中转背后的真实来源
            prov = {**(prov or {}), "platform": up["platform"], "platform_label": up["label"],
                    "upstream": up, "evidence": [up["detail"]] + list((prov or {}).get("evidence") or [])}
        out.append({
            "channel": r.get("channel", ""), "model": r.get("model", ""), "protocol": r.get("protocol", ""),
            "grade": r.get("score", {}).get("grade", ""), "total": r.get("score", {}).get("total", 0),
            "categories": r.get("score", {}).get("categories", {}),
            "hard_gate": r.get("score", {}).get("hard_gate", False),
            "risk": r.get("score", {}).get("risk", {}),
            "fails": sum(1 for c in checks if c.get("status") == "fail"),
            "warns": sum(1 for c in checks if c.get("status") == "warn"),
            "elapsed_s": r.get("elapsed_s", 0), "provider": prov,
        })
    return out


class WebApp:
    def __init__(self, config_dir, reports_dir, default_config: str | None = None,
                 secret: str | None = None, ui_path=None):
        self.config_dir = Path(config_dir).expanduser().resolve()
        self.reports_dir = Path(reports_dir).expanduser().resolve()
        self.reports_dir.mkdir(parents=True, exist_ok=True)
        self.default_config = Path(default_config).name if default_config else None
        self.secret = secret or secrets.token_urlsafe(24)
        self.share_key = os.environ.get("QUDAO_SHARE_KEY") or secrets.token_urlsafe(16)
        self.public_url = ""  # 分享链接用的对外地址，如 http://192.168.1.8:8765；空时由前端用当前地址
        # 远程协作：password 为空表示只允许本机；设置后，局域网同事用密码登录即可测试
        self.password = os.environ.get("QUDAO_PASSWORD", "").strip()
        self.sessions: dict[str, dict] = {}   # sid -> {"created": ts, "remote": bool}
        self.session_ttl = 12 * 3600          # 会话 12 小时
        self.local_ips: set[str] = set()  # 本机自己的网卡地址，从这些地址来的请求也算本机
        self.lock = threading.RLock()
        self.runs: dict[str, dict] = {}
        self.active_id: str | None = None
        self.log_files: dict[str, object] = {}
        self.connections: dict[str, dict] = {}
        self.cancelled: dict[str, threading.Event] = {}
        self.ui_template = Path(ui_path or Path(__file__).with_name("webui") / "index.html").read_text(encoding="utf-8")
        self._discover()

    # ---------- 登录会话 ----------
    def set_password(self, pw: str):
        self.password = (pw or "").strip()

    def password_enabled(self) -> bool:
        return bool(self.password)

    def check_password(self, pw: str) -> bool:
        if not self.password:
            return False
        return hmac.compare_digest(str(pw or ""), self.password)

    def new_session(self, remote: bool = True) -> str:
        sid = secrets.token_urlsafe(24)
        with self.lock:
            now = time.time()
            self._cleanup_sessions(now)
            self.sessions[sid] = {"created": now, "remote": remote}
        return sid

    def _cleanup_sessions(self, now: float | None = None):
        now = now or time.time()
        for sid, v in list(self.sessions.items()):
            if now - v.get("created", 0) > self.session_ttl:
                del self.sessions[sid]

    def get_session(self, sid: str) -> dict | None:
        if not sid:
            return None
        with self.lock:
            v = self.sessions.get(sid)
            if not v:
                return None
            if time.time() - v.get("created", 0) > self.session_ttl:
                del self.sessions[sid]
                return None
            return dict(v)

    def drop_session(self, sid: str):
        with self.lock:
            self.sessions.pop(sid, None)

    # ---------- 直连连接 ----------
    @staticmethod
    def _connection_spec(body: dict) -> dict:
        base = str(body.get("base_url") or "").strip()
        if not base:
            raise ApiError(400, "请填写上游地址")
        protocol = str(body.get("protocol") or "auto")
        if protocol not in ("auto", *model_catalog.OFFICIAL_PROTOCOLS):
            raise ApiError(400, f"未知协议 {protocol}")
        headers = body.get("headers") or {}
        if not isinstance(headers, dict) or len(headers) > 30:
            raise ApiError(400, "headers 必须是对象（最多 30 个头）")
        headers = {str(k): str(v) for k, v in headers.items()}
        try:
            timeout = min(60, max(1, int(body.get("timeout") or 8)))
        except (TypeError, ValueError):
            raise ApiError(400, "timeout 必须是整数")
        spec = {
            "base_url": base, "protocol": protocol, "api_key": str(body.get("api_key") or ""),
            "api_version": str(body.get("api_version") or ""), "region": str(body.get("region") or ""),
            "access_key": str(body.get("access_key") or ""), "secret_key": str(body.get("secret_key") or ""),
            "session_token": str(body.get("session_token") or ""), "headers": headers,
            "proxy": str(body.get("proxy") or ""), "timeout": timeout,
            "anthropic_version": str(body.get("anthropic_version") or ""),
            "auth": str(body.get("auth") or ""),
        }
        # 先触发一次 URL 校验，错误信息更友好
        try:
            model_catalog.normalize_base(base)
        except ValueError as e:
            raise ApiError(400, str(e))
        return spec

    def _cleanup_connections(self):
        now = time.time()
        for cid, c in list(self.connections.items()):
            if now - c.get("created", 0) > 7200:
                del self.connections[cid]
        while len(self.connections) > 64:
            oldest = min(self.connections, key=lambda k: self.connections[k].get("created", 0))
            del self.connections[oldest]

    @staticmethod
    def _public_connection(conn: dict) -> dict:
        ch = conn.get("channel") or {}
        return {
            "connection_id": conn["id"], "created": conn.get("created"),
            "protocol": conn.get("protocol", ""),
            "base_url": ch.get("base_url", ""), "path": ch.get("path", ""),
            "api_version": ch.get("api_version", ""), "region": ch.get("region", ""),
            "models": conn.get("models", []), "analysis": conn.get("analysis", {}),
            "attempts": conn.get("attempts", []), "error": conn.get("error", ""),
            "model_url": conn.get("model_url", ""), "ok": bool(conn.get("models")),
        }

    def add_connection(self, spec: dict) -> dict:
        result = model_catalog.detect(spec)
        conn = {
            "id": secrets.token_hex(8), "created": time.time(), "protocol": result["protocol"],
            "channel": result["channel"], "models": (result.get("analysis") or {}).get("models") or result["models"],
            "analysis": result["analysis"], "attempts": result["attempts"], "error": result["error"],
            "model_url": result["model_url"], "_spec": spec,
        }
        with self.lock:
            self._cleanup_connections()
            self.connections[conn["id"]] = conn
        return self._public_connection(conn)

    def get_connection(self, cid: str) -> dict:
        with self.lock:
            conn = self.connections.get(cid)
            if not conn:
                raise ApiError(404, "连接已过期，请重新获取模型列表")
            if time.time() - conn.get("created", 0) > 7200:
                del self.connections[cid]
                raise ApiError(404, "连接已过期，请重新获取模型列表")
            return conn

    # ---------- 配置 ----------
    def config_names(self) -> list[str]:
        if not self.config_dir.is_dir():
            return []
        return sorted(p.name for p in self.config_dir.glob("*.json") if p.is_file())

    def default_name(self) -> str | None:
        names = self.config_names()
        if self.default_config and self.default_config in names:
            return self.default_config
        if "channels.json" in names:
            return "channels.json"
        return names[0] if names else None

    def config_path(self, name: str) -> Path:
        if not isinstance(name, str) or not name.endswith(".json") or Path(name).name != name:
            raise ApiError(400, "非法的配置名")
        p = (self.config_dir / name).resolve()
        if p.parent != self.config_dir or not p.is_file():
            raise ApiError(404, f"找不到配置 {name}")
        return p

    @staticmethod
    def _check_name(name: str) -> str:
        if not isinstance(name, str) or not name.endswith(".json") or Path(name).name != name:
            raise ApiError(400, "配置名必须是 config/ 下的 xxx.json 文件名")
        if name.startswith("."):
            raise ApiError(400, "配置名不能以 . 开头")
        if len(name) > 80 or any(ch in name for ch in '\\/"\0'):
            raise ApiError(400, "配置名含非法字符")
        return name

    def config_raw(self, name: str) -> str:
        """返回配置文件原文（用于页面内编辑）。"""
        name = self._check_name(name)
        path = self.config_dir / name
        if not path.is_file():
            raise ApiError(404, f"找不到配置 {name}")
        try:
            return path.read_text(encoding="utf-8")
        except OSError as e:
            raise ApiError(400, f"读取失败: {e}")

    def _guard_idle(self, action: str):
        """运行中不允许改配置：runner 已经读过配置，改了会和这次运行不一致。"""
        with self.lock:
            if self.active_id:
                raise ApiError(409, f"有测试在运行，结束后再{action}", {"id": self.active_id})

    def save_config(self, name: str, text: str) -> dict:
        """保存配置原文：先校验 JSON 与配置结构，通过才落盘。"""
        self._guard_idle("保存配置")
        name = self._check_name(name)
        if not isinstance(text, str) or not text.strip():
            raise ApiError(400, "配置内容为空")
        if len(text) > MAX_BODY:
            raise ApiError(400, "配置内容过大")
        try:
            cfg = json.loads(text)
        except ValueError as e:
            raise ApiError(400, f"不是合法 JSON: {e}")
        if not isinstance(cfg, dict):
            raise ApiError(400, "配置必须是 JSON 对象")
        errors = [{"level": lv, "message": msg} for lv, msg in validate.validate_config(cfg) if lv == "error"]
        if errors:
            raise ApiError(400, "配置有错误，未保存", {"issues": errors})
        path = self.config_dir / name
        tmp = path.with_suffix(".json.tmp")
        try:
            tmp.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8")
            os.replace(tmp, path)
        except OSError as e:
            raise ApiError(500, f"保存失败: {e}")
        return {"name": name, "saved": True}

    def create_config(self, name: str, text: str | None = None) -> dict:
        self._guard_idle("新建配置")
        name = self._check_name(name)
        if (self.config_dir / name).exists():
            raise ApiError(409, f"配置 {name} 已存在")
        text = text or json.dumps({"channels": []}, ensure_ascii=False, indent=2)
        return self.save_config(name, text)

    def delete_config(self, name: str) -> dict:
        self._guard_idle("删除配置")
        name = self._check_name(name)
        path = self.config_dir / name
        if not path.is_file():
            raise ApiError(404, f"找不到配置 {name}")
        if name == self.default_name():
            rest = [n for n in self.config_names() if n != name]
            if rest:
                self.default_config = rest[0]
        try:
            path.unlink()
        except OSError as e:
            raise ApiError(500, f"删除失败: {e}")
        return {"name": name, "deleted": True}

    def config_names(self) -> list[str]:
        if not self.config_dir.is_dir():
            return []
        return sorted(p.name for p in self.config_dir.glob("*.json") if p.is_file())

    def _read_config(self, path: Path) -> dict:
        try:
            cfg = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as e:
            raise ApiError(400, f"读取配置失败: {e}")
        if not isinstance(cfg, dict):
            raise ApiError(400, "配置文件必须是 JSON 对象")
        return cfg

    def config_payload(self, name: str | None) -> dict:
        name = name or self.default_name()
        if not name:
            raise ApiError(404, "config 目录下没有 JSON 配置")
        path = self.config_path(name)
        cfg = self._read_config(path)
        issues = [{"level": lv, "message": msg} for lv, msg in validate.validate_config(cfg)]
        channels = []
        for ch in cfg.get("channels") or []:
            models = [m if isinstance(m, str) else m.get("name") for m in ch.get("models") or []]
            key_env = ch.get("api_key_env") or ch.get("access_key_env")
            channels.append({
                "name": ch.get("name", ""), "protocol": ch.get("protocol", "openai_chat"),
                "base_url": ch.get("base_url", ""), "enabled": ch.get("enabled", True) is not False,
                "models": [m for m in models if m],
                "key_env": key_env,
                "has_key": any(ch.get(k) for k in ("api_key", "api_key_env", "access_key_env")),
                "key_missing": bool(key_env) and key_env not in os.environ,
            })
        load = ((cfg.get("probes") or {}).get("load") or {})
        return {
            "name": name, "default": name == self.default_name(), "channels": channels,
            "probes": [{"id": pid, "name": PROBES[pid].name, "description": PROBES[pid].description}
                       for pid in DEFAULT_ORDER if pid in PROBES],
            "issues": issues,
            "defaults": {"parallel": 4, "requests": load.get("requests", 20),
                         "concurrency": load.get("concurrency", 5)},
        }

    # ---------- 运行 ----------
    def _adhoc_config(self, body: dict, conn: dict):
        spec = conn["_spec"]
        channel = dict(conn.get("channel") or {})
        selected = body.get("models") or [m.get("id") for m in conn.get("models") or []]
        if not isinstance(selected, list):
            raise ApiError(400, "models 必须是数组")
        selected = list(dict.fromkeys(str(m).strip() for m in selected if str(m).strip()))
        if any(len(m) > 200 for m in selected):
            raise ApiError(400, "模型名过长")
        if not selected:
            raise ApiError(400, "请至少选择一个模型，或手动填写模型名")
        metas = {m.get("id"): m for m in conn.get("models") or []}
        try:
            context_tokens = max(0, int(body.get("context_tokens") or 0))
        except (TypeError, ValueError):
            raise ApiError(400, "context_tokens 必须是整数")
        model_cfgs = []
        for mid in selected:
            meta = metas.get(mid) or {}
            mc: dict = {"name": mid, "meta": meta}
            if meta.get("vendor") and meta["vendor"] != "unknown":
                mc["vendor"] = meta["vendor"]
            if body.get("vision") is True:
                mc["vision"] = True
            if body.get("reasoning") is True:
                mc["reasoning"] = True
            if context_tokens:
                mc["context_tokens"] = context_tokens
            model_cfgs.append(mc)
        channel.update({"name": "adhoc", "models": model_cfgs})
        for k in ("api_key", "access_key", "secret_key", "session_token", "headers", "proxy", "auth"):
            if spec.get(k):
                channel[k] = spec[k]
        if channel.get("protocol") == "bedrock" and spec.get("access_key") and spec.get("secret_key"):
            channel["auth"] = "sigv4"
        elif channel.get("protocol") == "bedrock" and spec.get("api_key") and not channel.get("auth"):
            channel["auth"] = "bearer"
        if spec.get("timeout"):
            channel["timeout"] = spec["timeout"]
        if channel.get("protocol") == "anthropic":
            channel["anthropic_version"] = spec.get("anthropic_version") or spec.get("api_version") or "2023-06-01"
        host = urlsplit(channel.get("base_url", "")).hostname or channel.get("base_url", "")
        cfg = {
            "timeout": spec.get("timeout") or 30,
            "max_tokens": min(4096, max(64, int(body.get("max_tokens") or 1024))),
            "channels": [channel],
        }
        return cfg, f"adhoc:{host}", ["adhoc"], selected, conn.get("analysis") or {}

    def start_run(self, body: dict) -> str:
        if not isinstance(body, dict):
            raise ApiError(400, "请求体必须是 JSON 对象")
        with self.lock:
            if self.active_id:
                raise ApiError(409, "已有测试在运行，请等它结束", {"id": self.active_id})
            probes = body.get("probes") or list(DEFAULT_ORDER)
            if not isinstance(probes, list) or not probes:
                raise ApiError(400, "probes 必须是非空数组")
            unknown = [p for p in probes if p not in PROBES]
            if unknown:
                raise ApiError(400, f"未知探针: {unknown}")
            probes = list(dict.fromkeys(probes))

            conn = None
            if body.get("connection_id"):
                conn = self.get_connection(str(body["connection_id"]))
                cfg, label, run_channels, models, model_analysis = self._adhoc_config(body, conn)
            else:
                name = body.get("config") or self.default_name()
                path = self.config_path(name)
                cfg = self._read_config(path)
                label = name
                channels = body.get("channels") or []
                models = body.get("models") or []
                if not isinstance(channels, list) or not isinstance(models, list):
                    raise ApiError(400, "channels / models 必须是数组")
                known_channels = {ch.get("name") for ch in cfg.get("channels") or []}
                known_models = {m if isinstance(m, str) else m.get("name") for ch in cfg.get("channels") or []
                                for m in ch.get("models") or []}
                if channels and any(c not in known_channels for c in channels):
                    raise ApiError(400, "选择里有不存在的渠道")
                if models and any(m not in known_models for m in models):
                    raise ApiError(400, "选择里有不存在的模型")
                run_channels, model_analysis = channels, None

            issues = validate.validate_config(cfg)
            errors = [{"level": lv, "message": msg} for lv, msg in issues if lv == "error"]
            if errors:
                raise ApiError(400, "配置有错误，无法开始", {"issues": errors})

            try:
                parallel = min(16, max(1, int(body.get("parallel") or 4)))
            except (TypeError, ValueError):
                raise ApiError(400, "parallel 必须是整数")
            load = cfg.setdefault("probes", {}).setdefault("load", {})
            for key, top in (("requests", 500), ("concurrency", 100)):
                if body.get(key) not in (None, ""):
                    try:
                        load[key] = min(top, max(1, int(body[key])))
                    except (TypeError, ValueError):
                        raise ApiError(400, f"{key} 必须是整数")
            out = self.reports_dir / self._new_id()
            out.mkdir(parents=True, exist_ok=False)
            rid = out.name
            run = {
                "id": rid, "status": "running", "config": label, "started": _now(), "finished": "",
                "probes": probes, "channels": run_channels, "models": models, "parallel": parallel,
                "requests": load.get("requests"), "concurrency": load.get("concurrency"),
                "error": "", "results": [], "log": [], "_dir": out, "_started_ts": time.time(),
                "adhoc": bool(conn),
                "connection": ({"base_url": conn["channel"].get("base_url", ""),
                                "protocol": conn.get("protocol", "")} if conn else None),
                "model_analysis": model_analysis,
                "provider_summary": providers.channel_analysis([], model_analysis) if model_analysis else None,
                "provider_summaries": ({"adhoc": providers.channel_analysis([], model_analysis)} if model_analysis else {}),
                "_secrets": [v for ch in cfg.get("channels") or []
                             for v in (ch.get("api_key"), ch.get("access_key"), ch.get("secret_key"), ch.get("session_token"))
                             if v],
            }
            self.runs[rid] = run
            self.active_id = rid
            self.cancelled[rid] = threading.Event()
            try:
                self.log_files[rid] = open(out / "run.log", "w", encoding="utf-8", buffering=1)
            except OSError as e:
                self.active_id = None
                raise ApiError(500, f"无法创建运行日志: {e}")
            self._persist(rid)
            t = threading.Thread(target=self._execute, args=(rid, cfg, out, probes, run_channels or None,
                                                             models or None, parallel), daemon=True)
            run["_thread"] = t
            t.start()
            return rid

    def _new_id(self) -> str:
        base = datetime.now().strftime("%Y%m%d-%H%M%S")
        while True:
            rid = f"{base}-{secrets.token_hex(2)}"
            if not (self.reports_dir / rid).exists():
                return rid

    def _execute(self, rid, cfg, out: Path, probes, channels, models, parallel):
        def progress(done, total):
            run = self.runs.get(rid)
            if not run:
                return
            run["progress"] = {"done": done, "total": total, "percent": round(100 * done / max(total, 1))}

        try:
            summary = runner.run(cfg, str(out), probes, channels, models, parallel,
                                 lambda msg: self._log(rid, msg), on_progress=progress,
                                 cancelled=self.cancelled.get(rid))
            report.write(summary, str(out / "report.html"))
            compact = _compact(summary)
            ev = self.cancelled.get(rid)
            was_cancelled = bool(ev and ev.is_set())
            with self.lock:
                run = self.runs[rid]
                run.update(status="cancelled" if was_cancelled else "done", finished=_now(), results=compact,
                           probes=summary.get("probes", probes),
                           error="" if not was_cancelled else "运行被取消：只完成了取消前已开始的目标")
                run["progress"] = {"done": len(compact), "total": len(compact), "percent": 100}
                by_channel = {}
                for row in compact:
                    p = row.get("provider")
                    mix = ((p or {}).get("upstream") or {}).get("mix") or []
                    if len(mix) >= 2:  # 混合资源：每个抽样到的上游都计入渠道汇总
                        by_channel.setdefault(row.get("channel") or "", []).extend(
                            {**p, "platform": x["platform"]} for x in mix)
                    else:
                        by_channel.setdefault(row.get("channel") or "", []).append(p)
                per = {ch: providers.channel_analysis(vals, run.get("model_analysis") if run.get("adhoc") else None)
                       for ch, vals in by_channel.items()}
                run["provider_summaries"] = per
                run["provider_summary"] = (per.get("adhoc") if run.get("adhoc")
                                           else (next(iter(per.values())) if len(per) == 1 else None))
                run["_finished_ts"] = time.time()
        except Exception as e:
            with self.lock:
                run = self.runs[rid]
                run.update(status="failed", finished=_now(),
                           error=f"{type(e).__name__}: {e}\n{traceback.format_exc()[-1500:]}")
                run["_finished_ts"] = time.time()
                self._log(rid, f"运行失败: {type(e).__name__}: {e}")
        finally:
            with self.lock:
                f = self.log_files.pop(rid, None)
                if f:
                    try:
                        f.close()
                    except OSError:
                        pass
                self.active_id = None
                self.cancelled.pop(rid, None)
                if not self.runs[rid].get("finished"):
                    self.runs[rid]["finished"] = _now()
                if not self.runs[rid].get("_finished_ts"):
                    self.runs[rid]["_finished_ts"] = time.time()
                self._persist(rid)

    def _log(self, rid: str, msg: str):
        line = f"{datetime.now().strftime('%H:%M:%S')} {msg}"
        for secret in self.runs.get(rid, {}).get("_secrets", []):
            if secret:
                line = line.replace(str(secret), "***")
        with self.lock:
            run = self.runs.get(rid)
            if not run:
                return
            run["log"].append(line)
            if len(run["log"]) > 4000:
                del run["log"][:1000]
            f = self.log_files.get(rid)
            if f and not getattr(f, "closed", False):
                try:
                    f.write(line + "\n")
                except OSError:
                    pass

    def _persist(self, rid: str):
        run = self.runs.get(rid)
        if not run:
            return
        data = {k: v for k, v in run.items() if not k.startswith("_") and k != "log"}
        data["report"] = (self.reports_dir / rid / "report.html").is_file()
        tmp = self.reports_dir / rid / "run.json.tmp"
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, self.reports_dir / rid / "run.json")

    def _public(self, run: dict) -> dict:
        data = {k: v for k, v in run.items() if not k.startswith("_") and k != "log"}
        if run.get("_started_ts"):
            end = run.get("_finished_ts") or (time.time() if run["status"] == "running" else None)
            data["elapsed_s"] = round(end - run["_started_ts"], 1) if end else None
        else:
            data["elapsed_s"] = _elapsed(data.get("started"), data.get("finished"))
        data["report_url"] = f"/reports/{run['id']}/report.html" if (self.reports_dir / run["id"] / "report.html").is_file() else ""
        data["log"] = list(run.get("log", []))[-300:]
        return data

    def get_run(self, rid: str, tail: int = 300) -> dict:
        if not RUN_ID_RE.match(rid or ""):
            raise ApiError(404, "找不到运行")
        with self.lock:
            run = self.runs.get(rid)
            if not run:
                raise ApiError(404, "找不到运行")
            data = self._public(run)
        if not data["log"]:
            log_path = self.reports_dir / rid / "run.log"
            if log_path.is_file():
                lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()
                data["log"] = lines[-max(1, tail):]
        return data

    def cancel_run(self, rid: str) -> dict:
        """请求取消：只阻止后续目标/探针启动，已发出的请求仍会跑完。"""
        with self.lock:
            if rid not in self.runs:
                raise ApiError(404, "找不到运行")
            if self.runs[rid].get("status") != "running":
                raise ApiError(409, "该运行已结束，无需取消")
            ev = self.cancelled.get(rid)
            if ev is None:
                raise ApiError(409, "该运行不是本进程启动的，无法取消")
            ev.set()
        self._log(rid, "收到取消请求：不再启动新的探针/目标，已发出的请求会继续到结束")
        return {"id": rid, "cancel": "requested"}

    def list_runs(self) -> list[dict]:
        with self.lock:
            runs = sorted(self.runs.values(), key=lambda r: r.get("started", ""), reverse=True)
            return [{k: v for k, v in self._public(r).items() if k != "log"} for r in runs[:50]]

    def delete_run(self, rid: str) -> dict:
        """删除一次运行的全部产物（整个 reports/<id>/ 目录）。"""
        if not RUN_ID_RE.match(rid or ""):
            raise ApiError(404, "找不到运行")
        with self.lock:
            if self.active_id == rid:
                raise ApiError(409, "该运行还在进行中，先取消再删除")
            base = (self.reports_dir / rid).resolve()
            if base.parent != self.reports_dir or not base.is_dir():
                raise ApiError(404, "找不到运行")
            self.runs.pop(rid, None)
            self.cancelled.pop(rid, None)
        try:
            shutil.rmtree(base)
        except OSError as e:
            raise ApiError(500, f"删除失败: {e}")
        return {"id": rid, "deleted": True}

    def share_url(self, rid: str) -> dict:
        """生成只读分享链接。带 share_key，可断言不属于运行、也不暴露控制台令牌。"""
        if not RUN_ID_RE.match(rid or ""):
            raise ApiError(404, "找不到运行")
        if not (self.reports_dir / rid / "report.html").is_file():
            raise ApiError(404, "该运行还没有报告")
        path = f"/share/{self.share_token(rid)}/{rid}/report.html"
        return {"id": rid, "path": path, "url": (self.public_url.rstrip("/") + path) if self.public_url else ""}

    def share_token(self, rid: str) -> str:
        """每个运行单独的分享令牌：拿到 A 报告的链接，改运行 ID 也打不开 B 报告。"""
        mac = hmac.new(self.share_key.encode(), rid.encode(), "sha256").digest()
        return base64.urlsafe_b64encode(mac[:16]).decode().rstrip("=")

    # ---------- 历史 ----------
    def _discover(self):
        if not self.reports_dir.is_dir():
            return
        for d in self.reports_dir.iterdir():
            if not d.is_dir() or not RUN_ID_RE.match(d.name):
                continue
            run = self._load_dir(d)
            if run:
                self.runs[run["id"]] = run

    def _load_dir(self, d: Path) -> dict | None:
        rj = d / "run.json"
        if rj.is_file():
            try:
                data = json.loads(rj.read_text(encoding="utf-8"))
                data["_dir"] = d
                for key, default in (("config", ""), ("started", ""), ("finished", ""), ("probes", []),
                                     ("channels", []), ("models", []), ("results", []), ("error", "")):
                    data.setdefault(key, default)
                if data.get("status") == "running":
                    data["status"] = "interrupted"
                    data["error"] = "服务重启，运行被中断"
                data.setdefault("log", [])
                return data
            except (OSError, ValueError):
                pass
        res = d / "results.json"
        if res.is_file():
            try:
                summary = json.loads(res.read_text(encoding="utf-8"))
                return {
                    "id": d.name, "status": "done", "config": "", "started": summary.get("started", ""),
                    "finished": summary.get("finished", ""), "probes": summary.get("probes", []),
                    "channels": [], "models": [], "parallel": None, "requests": None, "concurrency": None,
                    "error": "", "results": _compact(summary), "log": [], "_dir": d,
                }
            except (OSError, ValueError):
                return None
        return None

    # ---------- 静态文件 ----------
    def share_file(self, token: str, rid: str, filename: str) -> Path:
        if not RUN_ID_RE.match(rid or "") or not hmac.compare_digest(str(token or ""), self.share_token(rid)):
            raise ApiError(404, "链接无效或已失效")
        if filename not in SHARE_FILES:
            raise ApiError(404, "分享链接只提供报告本身")
        return self.report_file(rid, filename)

    def export_report(self, rid: str) -> tuple[bytes, str]:
        """导出可直接发给客户的单文件 HTML。

        报告本身就是自包含的（内联样式/SVG，无外部依赖），这里只做两件事：
          1. 在标题区插入"导出时间 + 运行 ID"，方便对账；
          2. 把文件名改成带渠道与日期的名字，客户收到就知道是哪次报告。
        """
        if not RUN_ID_RE.match(rid or ""):
            raise ApiError(404, "找不到运行")
        path = self.reports_dir / rid / "report.html"
        if not path.is_file():
            raise ApiError(404, "该运行还没有报告")
        html = path.read_text(encoding="utf-8", errors="replace")
        run = self.runs.get(rid) or {}
        stamp = datetime.now().astimezone().strftime("%Y-%m-%d %H:%M")
        banner = (f'<div style="margin:0 0 14px;padding:9px 13px;background:#f8f9fd;'
                  f'border:1px solid #e4e8f1;border-left:3px solid #4f46e5;border-radius:9px;'
                  f'font-size:12px;color:#475467">运行 <b>{html_escape(rid)}</b>'
                  f' · 导出时间 {stamp} · 本文件为离线单文件报告，可直接打开或转发</div>')
        # 插到 <h1> 之后
        marker = "</h1>"
        if marker in html:
            html = html.replace(marker, marker + banner, 1)
        # 文件名必须只含安全字符：冒号等会被浏览器/系统拒绝
        label = re.sub(r"[^A-Za-z0-9._-]+", "-", str(run.get("config") or "report")).strip("-")[:40] or "report"
        fname = f"qudao-{label}-{rid}.html"
        return html.encode("utf-8"), fname

    def report_file(self, rid: str, filename: str) -> Path:
        if not RUN_ID_RE.match(rid or "") or filename not in REPORT_FILES:
            raise ApiError(404, "找不到文件")
        base = (self.reports_dir / rid).resolve()
        p = (base / filename).resolve()
        if p.parent != base or not p.is_file():
            raise ApiError(404, "找不到文件")
        return p


def html_escape(v: object) -> str:
    import html as _html
    return _html.escape(str(v if v is not None else ""))


def login_page() -> str:
    """远程访问的登录页：只有一个密码框。"""
    return """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>qudao 上游渠道测试台 · 登录</title>
<style>
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;
  background:linear-gradient(160deg,#f4f6fb,#eef1f8);font:14.5px/1.6 -apple-system,"PingFang SC",sans-serif;color:#0f172a}
.card{background:#fff;border:1px solid #e4e8f1;border-radius:18px;box-shadow:0 12px 40px rgba(15,23,42,.08);
  padding:30px 32px;width:min(400px,92vw)}
.brand{display:flex;align-items:center;gap:11px;margin-bottom:18px}
.logo{width:36px;height:36px;border-radius:11px;background:linear-gradient(135deg,#6366f1,#0ea5e9);
  display:flex;align-items:center;justify-content:center;color:#fff;font-weight:800;font-size:18px}
h1{font-size:16px;margin:0}
.sub{font-size:12px;color:#667085;margin-top:2px}
label{display:flex;flex-direction:column;gap:6px;font-size:12.5px;color:#667085;margin:14px 0 6px}
input{border:1px solid #d5dbe9;border-radius:11px;padding:10px 13px;font:inherit;width:100%}
input:focus{outline:none;border-color:#6366f1;box-shadow:0 0 0 3px rgba(99,102,241,.14)}
button{width:100%;height:42px;margin-top:16px;border:0;border-radius:11px;background:#4f46e5;color:#fff;
  font:inherit;font-weight:650;cursor:pointer}
button:hover{background:#4338ca}
button:disabled{opacity:.5;cursor:not-allowed}
.err{background:#fef2f2;color:#991b1b;border:1px solid #fecaca;border-radius:10px;
  padding:9px 12px;font-size:12.5px;margin-top:12px;display:none}
.err.show{display:block}
.hint{margin-top:16px;font-size:11.5px;color:#98a2b3;line-height:1.6}
</style></head><body>
<div class="card">
  <div class="brand"><span class="logo">q</span><div><h1>qudao 上游渠道测试台</h1>
    <div class="sub">同事访问：输入访问密码即可开始测试</div></div></div>
  <form id="f">
    <label>访问密码<input id="pw" type="password" autocomplete="current-password" autofocus></label>
    <button type="submit" id="go">进入</button>
    <div class="err" id="err"></div>
  </form>
  <div class="hint">密码由启动服务的人设定。登录后你能选配置、勾模型与探针并启动测试，
    但看不到配置文件里的明文密钥，也不能改动配置。</div>
</div>
<script>
document.querySelector("#f").addEventListener("submit", async (e) => {
  e.preventDefault();
  const btn = document.querySelector("#go"), err = document.querySelector("#err");
  btn.disabled = true; btn.textContent = "登录中…"; err.classList.remove("show");
  try {
    const r = await fetch("/api/login", {method: "POST",
      headers: {"Content-Type": "application/json"},
      body: JSON.stringify({password: document.querySelector("#pw").value})});
    const j = await r.json();
    if (!r.ok) throw new Error(j.error || ("HTTP " + r.status));
    location.href = "/";
  } catch (ex) {
    err.textContent = ex.message; err.classList.add("show");
    btn.disabled = false; btn.textContent = "进入";
  }
});
</script></body></html>"""


def _elapsed(started: str, finished: str) -> float | None:
    try:
        a = datetime.fromisoformat(started)
        b = datetime.fromisoformat(finished) if finished else datetime.now().astimezone()
        return round((b - a).total_seconds(), 1)
    except (TypeError, ValueError):
        return None


def make_handler(app: WebApp):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = f"qudao/{__version__}"

        def log_message(self, *args):
            pass

        # ---------- 响应 ----------
        def _send(self, status: int, data: bytes, ctype: str, extra_headers: dict | None = None):
            self.send_response(status)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            for k, v in (extra_headers or {}).items():
                self.send_header(k, v)
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.end_headers()
            self.wfile.write(data)

        def _json(self, status: int, obj):
            self._send(status, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8")

        def _html(self, status: int, text: str):
            self._send(status, text.encode(), "text/html; charset=utf-8")

        # ---------- 访问控制 ----------
        def _is_local(self) -> bool:
            """只有本机直连才算管理员。带转发头说明经过了反向代理，按外部访问处理。"""
            if any(self.headers.get(h) for h in ("X-Forwarded-For", "X-Real-IP", "Forwarded")):
                return False
            ip = self.client_address.get(0) if hasattr(self.client_address, "get") else self.client_address[0]
            # 只认真正的回环地址。内网 IP 属于"局域网里的另一台机器"，不能算本机，
            # 否则同网段任何人都能打开控制台并读到明文密钥。
            return is_loopback(ip)

        def _session_id(self) -> str:
            raw = self.headers.get("Cookie") or ""
            for part in raw.split(";"):
                k, _, v = part.strip().partition("=")
                if k == "qudao_sid":
                    return v.strip()
            return ""

        def _role(self) -> str:
            """admin=本机；user=已登录的远程同事；guest=未登录的远程。"""
            if self._is_local():
                return "admin"
            ses = app.get_session(self._session_id())
            if ses:
                return "user"
            return "guest"

        def _deny_remote(self, role: str = "guest"):
            if role == "guest" and app.password_enabled():
                raise ApiError(401, "需要登录：请在上方输入访问密码", {"login": True})
            raise ApiError(403, "控制台、配置和报告只允许本机访问；外部只能打开分享链接")

        # ---------- GET ----------
        def do_GET(self):
            try:
                u = urllib.parse.urlsplit(self.path)
                path = urllib.parse.unquote(u.path)
                q = urllib.parse.parse_qs(u.query)
                role = self._role()
                # 允许未登录访问的范围：分享链接；以及"已开启密码"时的登录页与登录接口。
                # 没设密码时，远程连登录页都不该给（否则等于没鉴权），一律 403。
                open_paths = path.startswith("/share/")
                if app.password_enabled():
                    open_paths = open_paths or path in ("/", "/index.html", "/static/app.js",
                                                        "/api/login", "/api/session")
                if role == "guest" and not open_paths:
                    self._deny_remote(role)
                if path in ("/", "/index.html"):
                    if role == "guest":
                        return self._html(200, login_page())
                    page = (app.ui_template.replace("{{TOKEN}}", app.secret)
                            .replace("{{VERSION}}", __version__)
                            .replace("{{ROLE}}", role))
                    return self._html(200, page)
                if path == "/api/session":
                    return self._json(200, {"role": role, "password_required": app.password_enabled()})
                if path == "/static/app.js":
                    p = Path(__file__).with_name("webui") / "app.js"
                    return self._send(200, p.read_bytes(), "application/javascript; charset=utf-8")
                if path == "/api/probes":
                    return self._json(200, {"probes": [
                        {"id": pid, "name": PROBES[pid].name, "description": PROBES[pid].description}
                        for pid in DEFAULT_ORDER if pid in PROBES]})
                if path == "/api/configs":
                    return self._json(200, {"configs": app.config_names(), "default": app.default_name()})
                if path == "/api/config":
                    return self._json(200, app.config_payload(q.get("name", [None])[0]))
                if path == "/api/config/raw":
                    if role != "admin":
                        raise ApiError(403, "只有本机管理员能读取配置原文（含明文密钥）")
                    name = q.get("name", [""])[0]
                    return self._json(200, {"name": name, "text": app.config_raw(name)})
                if path == "/api/config/template":
                    return self._json(200, {"text": json.dumps(CONFIG_TEMPLATE, ensure_ascii=False, indent=2)})
                if path == "/api/runs":
                    return self._json(200, {"runs": app.list_runs()})
                if path.startswith("/api/runs/"):
                    rid = path[len("/api/runs/"):].strip("/")
                    return self._json(200, app.get_run(rid))
                if path.startswith("/export/"):
                    if role == "guest":
                        self._deny_remote(role)
                    rid = path[len("/export/"):].strip("/")
                    if rid.endswith(".html"):
                        rid = rid[:-5]
                    data, fname = app.export_report(rid)
                    return self._send(200, data, "text/html; charset=utf-8", {
                        "Content-Disposition": f'attachment; filename="{fname}"'})
                if path.startswith("/reports/") or path.startswith("/share/"):
                    parts = path.strip("/").split("/")
                    if path.startswith("/reports/"):
                        if len(parts) != 3:
                            raise ApiError(404, "找不到文件")
                        p = app.report_file(parts[1], parts[2])
                    else:  # /share/<key>/<rid>/<file>
                        if len(parts) != 4:
                            raise ApiError(404, "找不到文件")
                        p = app.share_file(parts[1], parts[2], parts[3])
                    ctype = {"html": "text/html; charset=utf-8", "json": "application/json; charset=utf-8",
                             "jsonl": "application/x-ndjson; charset=utf-8"}.get(p.suffix.lstrip("."), "text/plain; charset=utf-8")
                    return self._send(200, p.read_bytes(), ctype)
                raise ApiError(404, "找不到页面")
            except ApiError as e:
                return self._json(e.status, {"error": e.message, **e.extra})
            except Exception as e:
                return self._json(500, {"error": f"{type(e).__name__}: {e}"})

        # ---------- POST ----------
        def _handle_auth(self, path: str):
            if path == "/api/logout":
                app.drop_session(self._session_id())
                self.send_response(200)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Set-Cookie", "qudao_sid=; Path=/; Max-Age=0; HttpOnly; SameSite=Lax")
                body = b'{"ok": true}'
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)
                return
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > MAX_BODY:
                raise ApiError(400, "请求体为空或过大")
            body = json.loads(self.rfile.read(length).decode("utf-8", "replace") or "{}")
            if not app.password_enabled():
                raise ApiError(403, "服务端没有设置访问密码，远程访问已禁用")
            if not app.check_password(str(body.get("password") or "")):
                time.sleep(0.4)  # 轻微延迟，降低暴力尝试速度
                raise ApiError(401, "密码不正确")
            sid = app.new_session(remote=not self._is_local())
            payload = json.dumps({"ok": True}).encode()
            self.send_response(200)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Set-Cookie", f"qudao_sid={sid}; Path=/; HttpOnly; SameSite=Lax")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def do_POST(self):
            try:
                path = urllib.parse.urlsplit(self.path).path
                role = self._role()
                # 登录/登出不需要管理令牌
                if path in ("/api/login", "/api/logout"):
                    return self._handle_auth(path)
                if role == "guest":
                    self._deny_remote(role)
                if path not in ("/api/runs", "/api/connection/models", "/api/runs/cancel",
                                "/api/config/save", "/api/config/create", "/api/runs/share"):
                    raise ApiError(404, "找不到接口")
                # 远程同事可以跑测试、取消、分享；不能改配置
                if role != "admin" and path.startswith("/api/config/"):
                    raise ApiError(403, "只有本机管理员能修改配置文件")
                if not hmac.compare_digest(self.headers.get("X-Qudao-Token", ""), app.secret):
                    raise ApiError(403, "令牌无效，请刷新页面")
                length = int(self.headers.get("Content-Length") or 0)
                if length <= 0 or length > MAX_BODY:
                    raise ApiError(400, "请求体为空或过大")
                body = json.loads(self.rfile.read(length).decode("utf-8", "replace"))
                if not isinstance(body, dict):
                    raise ApiError(400, "请求体必须是 JSON 对象")
                if path == "/api/connection/models":
                    spec = app._connection_spec(body)
                    return self._json(200, app.add_connection(spec))
                if path == "/api/runs/cancel":
                    return self._json(200, app.cancel_run(str(body.get("id") or "")))
                if path == "/api/runs/share":
                    return self._json(200, app.share_url(str(body.get("id") or "")))
                if path == "/api/config/save":
                    return self._json(200, app.save_config(str(body.get("name") or ""), str(body.get("text") or "")))
                if path == "/api/config/create":
                    return self._json(201, app.create_config(str(body.get("name") or ""),
                                                             body.get("text") or None))
                rid = app.start_run(body)
                return self._json(202, {"id": rid})
            except ApiError as e:
                return self._json(e.status, {"error": e.message, **e.extra})
            except (ValueError, UnicodeDecodeError):
                return self._json(400, {"error": "请求体不是合法 JSON"})
            except Exception as e:
                return self._json(500, {"error": f"{type(e).__name__}: {e}"})

    # ---------- DELETE ----------
        def do_DELETE(self):
            try:
                path = urllib.parse.urlsplit(self.path).path
                role = self._role()
                if role != "admin":
                    raise ApiError(403, "只有本机管理员能删除报告或配置")
                if not path.startswith("/api/config/") and not path.startswith("/api/runs/"):
                    raise ApiError(404, "找不到接口")
                if not hmac.compare_digest(self.headers.get("X-Qudao-Token", ""), app.secret):
                    raise ApiError(403, "令牌无效，请刷新页面")
                target = urllib.parse.unquote(path.strip("/").split("/")[-1])
                if path.startswith("/api/runs/"):
                    return self._json(200, app.delete_run(target))
                return self._json(200, app.delete_config(target))
            except ApiError as e:
                return self._json(e.status, {"error": e.message, **e.extra})
            except Exception as e:
                return self._json(500, {"error": f"{type(e).__name__}: {e}"})

    return Handler


def lan_ip() -> str:
    """本机对外的内网 IP。UDP connect 不会真的发包，只是让系统选出默认出口网卡。"""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return ""
    finally:
        s.close()


def local_ips() -> set[str]:
    ips = {lan_ip()}
    try:
        ips |= {a[4][0] for a in socket.getaddrinfo(socket.gethostname(), None)}
    except OSError:
        pass
    return {i for i in ips if i}


def serve(host: str = "127.0.0.1", port: int = 8765, config_dir="config", reports_dir="reports",
          default_config: str | None = None, open_browser: bool = False, allow_remote: bool = False,
          public_url: str = "", password: str | None = None) -> int:
    if not is_loopback(host) and not allow_remote:
        print(f"拒绝监听 {host}：需要加 --allow-remote。")
        return 2
    if not is_loopback(host):
        # 环境变量兜底：--password 优先，其次 QUDAO_PASSWORD
        pw = (password if password is not None else os.environ.get("QUDAO_PASSWORD", "")).strip()
        if not pw:
            print("拒绝启动：对外开放必须设置访问密码（--password 或环境变量 QUDAO_PASSWORD）。")
            print("否则同网段任何人都能打开控制台、读到明文密钥并消耗你的额度。")
            return 2
    try:
        app = WebApp(config_dir, reports_dir, default_config=default_config)
    except OSError as e:
        print(f"启动失败: {e}")
        return 2
    try:
        srv = ThreadingHTTPServer((host, port), make_handler(app))
    except OSError as e:
        print(f"无法监听 {host}:{port}: {e}")
        return 2
    srv.daemon_threads = True
    actual = srv.server_address[1]
    shown = f"[{host}]" if ":" in host else host
    url = f"http://{shown}:{actual}/"
    app.local_ips = local_ips()
    if password is not None:
        app.set_password(password)
    if public_url:
        app.public_url = public_url.rstrip("/")
    elif not is_loopback(host):
        ip = host if host not in ("0.0.0.0", "::") else lan_ip()
        if ip:
            app.public_url = f"http://{ip}:{actual}"
    if is_loopback(host):
        url = f"http://{shown}:{actual}/"
    else:
        url = f"http://127.0.0.1:{actual}/"  # 控制台只能本机开，用 127.0.0.1 打开最稳
    print(f"qudao Web 控制台: {url}（仅本机）")
    print(f"配置目录: {Path(config_dir).resolve()}   报告目录: {Path(reports_dir).resolve()}")
    if app.public_url:
        print(f"分享链接地址: {app.public_url}/share/...（外部只能打开分享链接，看不到配置、密钥和其他报告）")
    else:
        print("提示: 当前只监听本机，分享链接别人打不开。要分享请加 --host 0.0.0.0 --allow-remote。")
    if open_browser:
        threading.Timer(0.4, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
    finally:
        srv.server_close()
    return 0
