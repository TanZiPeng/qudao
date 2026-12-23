"""Single-process customer inspection portal, separate from the local console."""

import hashlib
import http.client
import json
import os
import re
import secrets
import sqlite3
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from contextlib import closing
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit

from flask import Flask, g, jsonify, make_response, redirect, render_template, request
from werkzeug.exceptions import HTTPException
from werkzeug.security import check_password_hash, generate_password_hash

from .catalog import (CATALOG, NON_CHAT, OFFICIAL, PERFORMANCE, PROTOCOLS, effective_policy,
                      endpoint_base, is_official_url, validate_endpoint, validate_model)
from .inspection import (PROBE_GROUPS, PROBE_LABELS, check_group, inspect_resource, merge_result)
from .transport import get, post
from .workbench import Channel, Workbench, summarize


SCHEMA = """
PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS users(
 id INTEGER PRIMARY KEY, username TEXT UNIQUE, password TEXT, role TEXT, active INTEGER DEFAULT 1);
CREATE TABLE IF NOT EXISTS sessions(token TEXT PRIMARY KEY, owner INTEGER, expires INTEGER);
CREATE TABLE IF NOT EXISTS attempts(ip TEXT, created INTEGER);
CREATE TABLE IF NOT EXISTS policies(kind TEXT PRIMARY KEY, policy TEXT);
CREATE TABLE IF NOT EXISTS runs(
 id INTEGER PRIMARY KEY, owner INTEGER, kind TEXT, protocol TEXT, model TEXT, host TEXT,
 created TEXT, policy TEXT, status TEXT, result TEXT, note TEXT DEFAULT '',
 share TEXT UNIQUE, expires INTEGER, reviewed TEXT, progress TEXT, details TEXT, mappings TEXT,
 url TEXT);
CREATE INDEX IF NOT EXISTS by_owner ON runs(owner,id);
CREATE TABLE IF NOT EXISTS workbench(
 id TEXT PRIMARY KEY, owner INTEGER, token TEXT, expires REAL, payload TEXT);
"""
COOKIE = "qd_session"
MODEL_CONCURRENCY = max(1, int(os.environ.get("QUDAO_MODEL_CONCURRENCY", "3")))
INSPECT_SLOTS = threading.BoundedSemaphore(max(1, int(os.environ.get("QUDAO_INSPECT_CONCURRENCY", "24"))))


class BenchStore:
    def __init__(self, database):
        self.database = database

    def connect(self):
        connection = sqlite3.connect(self.database, timeout=10, isolation_level=None)
        connection.row_factory = sqlite3.Row
        return connection

    def load(self):
        with closing(self.connect()) as connection:
            rows = connection.execute("SELECT payload FROM workbench").fetchall()
        return [json.loads(row["payload"]) for row in rows]

    def put(self, entry):
        payload = {name: getattr(entry, name) for name in
                   ("owner", "token", "name", "kind", "protocol", "url", "models", "key",
                    "gateway", "id", "run_id")}
        payload["models"] = list(entry.models)
        payload["mapping"] = dict(entry.mapping)
        with closing(self.connect()) as connection:
            connection.execute("INSERT OR REPLACE INTO workbench(id,owner,token,expires,payload) "
                               "VALUES(?,?,?,?,?)", (entry.id, entry.owner, entry.token, None,
                                                     json.dumps(payload, ensure_ascii=False)))

    def delete(self, identity):
        with closing(self.connect()) as connection:
            connection.execute("DELETE FROM workbench WHERE id=?", (identity,))

    def clear(self, owner=None, token=None):
        with closing(self.connect()) as connection:
            if owner is not None:
                connection.execute("DELETE FROM workbench WHERE owner=?", (owner,))
            if token is not None:
                connection.execute("DELETE FROM workbench WHERE token=?", (token,))


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def require(condition, message="请求参数不正确", status=400):
    if not condition:
        raise HTTPException(description=message, response=make_response(jsonify(error=message), status))


def check_policy(policy):
    limits = {"samples": (3, 10), "min_success": (50, 100), "max_p95_ms": (500, 60000),
              "stream_samples": (3, 20), "max_ttft_p10_ms": (0, 60000),
              "max_ttft_avg_ms": (0, 60000), "max_ttft_p95_ms": (0, 60000), "min_tps": (0, 10000),
              "min_cache_hit": (0, 100), "cache_samples": (2, 20)}
    flags = {"require_stream", "require_tools", "require_incremental", "require_limit", "require_profile",
             "require_multiturn", "require_signature", "require_params", "require_cutoff", "require_identity",
             "require_cache"}
    require(isinstance(policy, dict) and set(policy) == set(limits) | flags)
    for field, (low, high) in limits.items():
        require(type(policy[field]) is int and low <= policy[field] <= high)
    require(all(type(policy[field]) is bool for field in flags))


def rerun_groups(kind, protocol, policy, result):
    merged = effective_policy({**CATALOG[kind]["policy"], **policy}, protocol)
    possible = {"basic"}
    for flag, group in (("require_stream", "stream"), ("require_profile", "profile"),
                        ("require_limit", "limit"), ("require_tools", "tools"),
                        ("require_params", "params"), ("require_multiturn", "multiturn"),
                        ("require_cutoff", "cutoff"), ("require_identity", "identity"),
                        ("require_cache", "cache")):
        if merged.get(flag):
            possible.add(group)
    if merged.get("require_signature") and CATALOG[kind]["family"] == "Claude":
        possible.add("signature")
    for item in (result or {}).get("models") or []:
        for check in item.get("checks") or []:
            possible.add(check.get("group") or check_group(check["name"]))
    return [key for key, _ in PROBE_GROUPS if key in possible]


def present(row, raw=False):
    record = dict(row)
    details = record.pop("details", None)
    record["policy"] = json.loads(record["policy"])
    record["result"] = json.loads(record["result"]) if record["result"] else None
    record["models"] = json.loads(record["models"]) if record["models"] else [record["model"]]
    record["mappings"] = json.loads(record["mappings"]) if record.get("mappings") else {}
    record["shared"] = bool(record.pop("share") and record["expires"] > time.time())
    record.pop("expires")
    if raw:
        record["requests"] = json.loads(details) if details else []
    return record


def create_app(directory="/var/lib/qudao-portal"):
    app = Flask(__name__, static_folder="portal_ui", static_url_path="")
    app.json.sort_keys = False
    app.config["MAX_CONTENT_LENGTH"] = 524288
    database = Path(directory) / "portal.db"
    workers = ThreadPoolExecutor(max_workers=max(1, int(os.environ.get("QUDAO_PORTAL_WORKERS", "8"))))
    discovery_slots = threading.BoundedSemaphore(3)

    def connect():
        connection = sqlite3.connect(database, timeout=10, isolation_level=None)
        connection.row_factory = sqlite3.Row
        return connection

    with closing(connect()) as connection:
        connection.executescript(SCHEMA)
        connection.execute("BEGIN IMMEDIATE")
        existing = {column["name"] for column in connection.execute("PRAGMA table_info(runs)")}
        for column in ("channel_name", "models", "connection_mode", "progress", "details", "mappings", "url"):
            if column not in existing:
                connection.execute(f"ALTER TABLE runs ADD COLUMN {column} TEXT")
        if not connection.execute("SELECT 1 FROM users").fetchone():
            password = secrets.token_urlsafe(24)
            initial = database.with_name("admin-password")
            initial.touch(mode=0o600, exist_ok=False)
            initial.write_text(password + "\n")
            connection.execute("INSERT INTO users(username,password,role) VALUES('admin',?,'admin')",
                               (generate_password_hash(password),))
        connection.execute("UPDATE runs SET url='https://'||host WHERE url IS NULL AND host IS NOT NULL AND host!=''")
        connection.execute("UPDATE runs SET status='failed',note='服务重启，请重新检测',progress=NULL "
                           "WHERE status IN ('queued','running')")
        connection.commit()
    bench = Workbench(BenchStore(database))

    @app.after_request
    def secure(response):
        response.headers.update({
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                                       "img-src 'self' data:; frame-ancestors 'none'; "
                                       "object-src 'none'; base-uri 'none'; form-action 'self'",
        })
        return response

    @app.errorhandler(HTTPException)
    def error(exception):
        if exception.response is not None:
            return exception.response
        return jsonify(error="无效请求或资源不存在"), exception.code

    @app.before_request
    def prepare():
        g.db = connect()
        if request.method == "POST":
            require(request.mimetype == "application/json", "仅支持 JSON", 415)
            require(request.headers.get("Sec-Fetch-Site", "same-origin") in ("same-origin", "none"),
                    "不允许跨站提交", 403)
            g.data = request.get_json()
            require(isinstance(g.data, dict))
        if request.path.startswith("/api/") and request.path != "/api/login":
            g.token = digest(request.cookies.get(COOKIE, ""))
            g.user = g.db.execute(
                "SELECT id,username,role FROM users JOIN sessions ON users.id=sessions.owner "
                "WHERE token=? AND active=1 AND expires>?", (g.token, time.time())).fetchone()
            require(g.user, "请重新登录", 401)
            g.admin = g.user["role"] == "admin"

    @app.teardown_request
    def finish(exception):
        if "db" in g:
            g.db.close()

    def text(field, limit=128):
        value = g.data.get(field)
        require(isinstance(value, str) and 0 < len(value) <= limit and value.strip() == value)
        return value

    def identifier():
        value = g.data.get("id")
        require(type(value) is int and 0 < value < 2**63)
        return value

    def admin_only():
        require(g.admin, "需要管理员权限", 403)

    def policies():
        result = {}
        for row in g.db.execute("SELECT * FROM policies"):
            kind = row["kind"]
            if kind not in CATALOG:
                continue
            policy = {**PERFORMANCE, **json.loads(row["policy"])}
            if CATALOG[kind]["family"] != "Claude":
                policy["require_signature"] = False
            result[kind] = policy
        return result

    @app.get("/")
    def home():
        return app.send_static_file("index.html")

    @app.get("/healthz")
    def health():
        g.db.execute("SELECT id FROM users LIMIT 1")
        return {"ok": True}

    @app.post("/api/login")
    def login():
        username, password = text("username", 40), text("password")
        stamp = int(time.time())
        address = request.remote_addr
        g.db.execute("BEGIN IMMEDIATE")
        g.db.execute("DELETE FROM attempts WHERE created<?", (stamp - 300,))
        g.db.execute("DELETE FROM sessions WHERE expires<=?", (stamp,))
        count = g.db.execute("SELECT count(*) FROM attempts WHERE ip=?", (address,)).fetchone()[0]
        require(count < 15, "登录次数过多，请稍后重试", 429)
        g.db.execute("INSERT INTO attempts VALUES(?,?)", (address, stamp))
        g.db.commit()
        user = g.db.execute("SELECT * FROM users WHERE username=? AND active=1", (username,)).fetchone()
        require(user and check_password_hash(user["password"], password), "账号或密码错误", 401)
        token = secrets.token_urlsafe(32)
        g.db.execute("INSERT INTO sessions VALUES(?,?,?)", (digest(token), user["id"], stamp + 43200))
        response = jsonify(ok=True)
        response.set_cookie(COOKIE, token, secure=request.is_secure, httponly=True, samesite="Strict",
                            max_age=43200)
        return response

    @app.post("/api/logout")
    def logout():
        g.db.execute("DELETE FROM sessions WHERE token=?", (g.token,))
        response = jsonify(ok=True)
        response.delete_cookie(COOKIE, secure=request.is_secure, httponly=True, samesite="Strict")
        return response

    @app.post("/api/password")
    def change_password():
        old, new = text("current"), text("password")
        require(len(new) >= 12 and old != new, "请使用至少 12 位的新密码")
        owner = g.user["id"]
        previous = g.db.execute("SELECT password FROM users WHERE id=?", (owner,)).fetchone()[0]
        require(check_password_hash(previous, old), "原密码错误", 403)
        replacement = generate_password_hash(new)
        g.db.execute("BEGIN IMMEDIATE")
        require(g.db.execute("UPDATE users SET password=? WHERE id=? AND password=?",
                             (replacement, owner, previous)).rowcount, "密码已更新，请重新登录", 409)
        g.db.execute("DELETE FROM sessions WHERE owner=?", (owner,))
        g.db.commit()
        if g.admin:
            database.with_name("admin-password").unlink(missing_ok=True)
        return {"ok": True}

    @app.post("/api/users")
    def create_user():
        admin_only()
        username, password = text("username", 40), text("password")
        require(re.fullmatch(r"[\w.-]{2,40}", username) and len(password) >= 12,
                "用户名至少 2 位，密码至少 12 位")
        try:
            g.db.execute("INSERT INTO users(username,password,role) VALUES(?,?,'customer')",
                         (username, generate_password_hash(password)))
        except sqlite3.IntegrityError:
            return jsonify(error="用户名已存在"), 409
        return {"ok": True}

    @app.post("/api/access")
    def access():
        admin_only()
        owner = identifier()
        active = g.data.get("active")
        require(type(active) is bool)
        g.db.execute("BEGIN IMMEDIATE")
        require(g.db.execute("UPDATE users SET active=? WHERE id=? AND role='customer'",
                             (active, owner)).rowcount)
        if not active:
            g.db.execute("DELETE FROM sessions WHERE owner=?", (owner,))
            g.db.execute("UPDATE runs SET share=NULL WHERE owner=?", (owner,))
        g.db.commit()
        if not active:
            bench.clear(owner=owner)
        return {"ok": True}

    @app.post("/api/policy")
    def policy():
        admin_only()
        kind = text("kind")
        require(kind in CATALOG)
        check_policy(g.data.get("policy"))
        g.db.execute("INSERT OR REPLACE INTO policies VALUES(?,?)", (kind, json.dumps(g.data["policy"])))
        return {"ok": True}

    @app.get("/api/state")
    def state():
        overrides = policies()
        catalog = {kind: {**info, "official": kind in OFFICIAL, "policy": overrides.get(kind, info["policy"])}
                   for kind, info in CATALOG.items()}
        users = []
        if g.admin:
            users = [dict(row, active=bool(row["active"])) for row in g.db.execute(
                "SELECT id,username,active FROM users WHERE role='customer' ORDER BY id DESC")]
        channels = bench.visible(g.user["id"])
        rows = g.db.execute("SELECT runs.*,username FROM runs JOIN users ON owner=users.id "
                            "WHERE ? OR owner=? ORDER BY runs.id DESC", (g.admin, g.user["id"]))
        return jsonify(user=dict(g.user), users=users, catalog=catalog, channels=channels,
                       protocols=PROTOCOLS, non_chat=sorted(NON_CHAT),
                       runs=[present(row) for row in rows])

    def execute(run_id, channel, snapshot, probes=None, base=None):
        def progress_write(text):
            try:
                with closing(connect()) as updater:
                    updater.execute("UPDATE runs SET progress=? WHERE id=? AND status='running'",
                                    (text, run_id))
            except sqlite3.Error:
                pass

        with closing(connect()) as connection:
            connection.execute("UPDATE runs SET status='running' WHERE id=?", (run_id,))
            try:
                base_models = {item["model"]: item for item in
                               ((base or {}).get("result") or {}).get("models", [])}
                transcripts = {item["model"]: item.get("requests", [])
                               for item in (base or {}).get("details", [])}
                if not connection.execute("SELECT active FROM users WHERE id=?",
                                          (channel.owner,)).fetchone()[0]:
                    connection.execute("UPDATE runs SET status='failed',note='客户已停用',progress=NULL "
                                       "WHERE id=?", (run_id,))
                    return

                def inspect_model(position, model):
                    upstream = channel.mapping.get(model)

                    def report(stage):
                        label = f"{model} → {upstream}" if upstream else model
                        prefix = "局部重测 · " if probes else ""
                        progress_write(f"{prefix}模型 {position}/{len(channel.models)} · {label} · {stage}")

                    failed = False
                    options = {"upstream": upstream}
                    if probes is not None:
                        options["probes"] = probes
                    with INSPECT_SLOTS:
                        try:
                            result = dict(inspect_resource(channel.kind, channel.protocol, channel.url, model,
                                                           channel.key, snapshot, post, report, **options))
                        except Exception:
                            failed = True
                            if base and model in base_models:
                                previous = base_models[model]
                                checks = [check for check in previous.get("checks", [])
                                          if check.get("name") != "局部重测执行异常"]
                                checks.append(dict(name="局部重测执行异常", ok=False,
                                                   detail="请核对配置后重试", group="rerun"))
                                result = dict(previous, passed=False, checks=checks)
                            else:
                                result = dict(passed=False, success=0, p95_ms=0, checks=[
                                    dict(name="执行异常", ok=False, detail="请核对配置后重试")])
                    requests = result.pop("requests", [])
                    if base and model in base_models and not failed:
                        result = merge_result(base_models[model], result, probes)
                    return model, requests, result

                results_by_model = {}
                positions = {model: position for position, model in enumerate(channel.models, 1)}
                with ThreadPoolExecutor(
                        max_workers=max(1, min(MODEL_CONCURRENCY, len(channel.models)))) as pool:
                    futures = [pool.submit(inspect_model, positions[model], model)
                               for model in channel.models]
                    for future in as_completed(futures):
                        model, requests, result = future.result()
                        transcripts[model] = requests
                        results_by_model[model] = dict(result, model=model)
                        results = [results_by_model[name] for name in channel.models
                                   if name in results_by_model]
                        summary = summarize(results, len(channel.models))
                        status = "running"
                        if len(results) == len(channel.models):
                            status = "pending" if summary["passed"] else "failed"
                        details = [{"model": name, "requests": transcripts.get(name, [])}
                                   for name in channel.models]
                        connection.execute("UPDATE runs SET status=?,result=?,progress=?,details=? WHERE id=?",
                                           (status, json.dumps(summary),
                                            None if status != "running" else
                                            f"已完成 {len(results)}/{len(channel.models)} 个模型",
                                            json.dumps(details, ensure_ascii=False), run_id))
            except Exception:
                connection.execute("UPDATE runs SET status='failed',note='检测异常，请检查接入配置后重试',"
                                   "progress=NULL WHERE id=?", (run_id,))

    def credentials(previous=None):
        kind, protocol = text("kind"), text("protocol")
        url = text("url", 1024).rstrip("/")
        require(kind in CATALOG and protocol in PROTOCOLS)
        try:
            validate_endpoint(kind, protocol, url)
        except ValueError as problem:
            require(False, str(problem))
        gateway = not is_official_url(kind, protocol, url)
        if previous and not g.data.get("key"):
            key = previous.key
        else:
            key = text("key", 8192)
        require(re.fullmatch(r"[!-~]+", key) and key not in url, "请检查密钥，勿将密钥填入地址")
        return kind, protocol, url, gateway, key

    def configuration(previous=None):
        kind, protocol, url, gateway, key = credentials(previous)
        name = text("name", 60) if "name" in g.data else CATALOG[kind]["name"]
        models = g.data.get("models", [g.data.get("model")])
        require(isinstance(models, list) and len(models) >= 1 and
                all(isinstance(model, str) for model in models), "请填写至少 1 个模型")
        require(len(set(models)) == len(models), "模型名称不能重复")
        raw_mapping = g.data.get("mapping", {})
        require(isinstance(raw_mapping, dict), "模型映射格式不正确")
        mapping = {}
        for source, target in raw_mapping.items():
            require(isinstance(source, str) and source in models, "模型映射只能针对已选模型")
            require(isinstance(target, str), "模型映射目标不正确")
            target = target.strip()
            if target and target != source:
                mapping[source] = target
        require(not any(key in value for value in [name, *models, *mapping.keys(), *mapping.values()]),
                "请检查密钥，勿将密钥填入其他字段")
        for model in models:
            try:
                validate_model(kind, protocol, model, gateway)
            except ValueError as problem:
                require(False, f"{model[:60]}：{problem}")
        for source, target in mapping.items():
            try:
                validate_model(kind, protocol, target, gateway)
            except ValueError as problem:
                require(False, f"{source[:40]} 映射到 {target[:60]}：{problem}")
        options = {"id": previous.id} if previous else {}
        return Channel(g.user["id"], g.token, name, kind, protocol, url, tuple(models), key,
                       gateway=gateway, mapping=mapping, **options)

    def idle_channel():
        entry = bench.get(g.user["id"], text("id"))
        require(entry, "渠道不存在或已过期，请重新添加", 404)
        require(not g.db.execute("SELECT 1 FROM runs WHERE id=? AND status IN ('queued','running')",
                                 (entry.run_id,)).fetchone(), "该渠道正在测试，请等待完成", 409)
        return entry

    @app.post("/api/models")
    def discover_models():
        with bench.lock:
            previous = idle_channel() if "id" in g.data else None
            kind, protocol, url, gateway, key = credentials(previous)
        base = endpoint_base(url, protocol)
        primary = base + "/v1/models" if protocol == "anthropic" else base + "/models"
        destinations = [primary]
        fallback = endpoint_base(url, "chat") + "/models"
        if fallback != primary:
            destinations.append(fallback)
        host = urlsplit(url).hostname or ""
        if protocol == "anthropic":
            headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
        elif protocol == "gemini" and host == "generativelanguage.googleapis.com":
            headers = {"x-goog-api-key": key}
        elif protocol == "azure" and host.endswith((".openai.azure.com", ".services.ai.azure.com")):
            headers = {"api-key": key}
        else:
            headers = {"Authorization": f"Bearer {key}"}
        require(discovery_slots.acquire(blocking=False), "模型列表加载繁忙，请稍后再试", 429)
        data, last_status = None, 0
        try:
            for destination in destinations:
                try:
                    status, _, body = get(destination, headers)
                except (OSError, http.client.HTTPException):
                    require(False, "无法连接上游，请检查网络、证书和接口地址", 502)
                last_status = status
                if status == 200:
                    try:
                        candidate = json.loads(body)
                    except (ValueError, RecursionError):
                        continue
                    rows = (candidate.get("data", candidate.get("models"))
                            if isinstance(candidate, dict) else candidate)
                    if isinstance(rows, list):
                        data = candidate
                        break
        finally:
            discovery_slots.release()
        if data is None:
            message = {401: "密钥无效或已过期", 403: "该密钥无权读取模型列表",
                       404: "此协议不支持模型列表，请手动填写",
                       429: "上游已限流，请稍后重试"}.get(last_status)
            if message is None:
                message = ("地址受限或模型列表格式异常，请检查接口地址" if last_status == 200
                           else f"读取模型列表失败（HTTP {last_status}）")
            require(False, message, 502)
        rows = data.get("data", data.get("models")) if isinstance(data, dict) else data
        require(isinstance(rows, list), "未识别模型列表，请手动填写", 502)
        models = {}
        skipped = 0
        for row in rows:
            model = row.get("id", row.get("name")) if isinstance(row, dict) else row
            if not isinstance(model, str) or key in model:
                skipped += 1
                continue
            model = model.removeprefix("models/")
            if "/models/" in model:
                model = model.rsplit("/models/", 1)[1]
            try:
                validate_model(kind, protocol, model, gateway)
            except ValueError:
                skipped += 1
                continue
            models[model] = None
        return jsonify(models=list(models), skipped=skipped)

    @app.post("/api/channel")
    def save_channel():
        with bench.lock:
            previous = idle_channel() if "id" in g.data else None
            entry = configuration(previous)
            visible = bench.visible(g.user["id"])
            require(previous or len(visible) < 12, "本次登录最多配置 12 个渠道")
            require(not any(item["name"] == entry.name and item["id"] != entry.id for item in visible),
                    "本次登录已有同名渠道，请使用其他名称")
            bench.save(entry)
        return {"ok": True, "id": entry.id}

    @app.post("/api/channel/key")
    def channel_key():
        with bench.lock:
            entry = bench.get(g.user["id"], text("id"))
            require(entry, "渠道不存在或已过期，请重新添加", 404)
            return {"ok": True, "key": entry.key}

    @app.post("/api/channel/copy")
    def copy_channel():
        with bench.lock:
            entry = bench.get(g.user["id"], text("id"))
            require(entry, "渠道不存在或已过期，请重新添加", 404)
            visible = bench.visible(g.user["id"])
            require(len(visible) < 12, "本次登录最多配置 12 个渠道")
            names = {item["name"] for item in visible}
            base = entry.name[:48]
            name = f"{base} 副本"
            index = 2
            while name in names:
                name = f"{base} 副本 {index}"
                index += 1
            copy = replace(entry, id=secrets.token_hex(12), name=name, run_id=None)
            bench.save(copy)
        return {"ok": True, "id": copy.id, "name": name}

    @app.post("/api/remove")
    def remove_channel():
        with bench.lock:
            bench.remove(idle_channel().id)
        return {"ok": True}

    @app.post("/api/run")
    def run():
        with bench.lock:
            temporary = "id" in g.data
            channel = idle_channel() if temporary else configuration()
            run_id = submit(channel)
            if temporary:
                bench.started(channel, run_id)
        return {"ok": True, "id": run_id}

    @app.post("/api/rerun")
    def rerun():
        run_id = identifier()
        row = g.db.execute("SELECT * FROM runs WHERE id=? AND owner=?",
                           (run_id, g.user["id"])).fetchone()
        require(row, "测试记录不存在", 404)
        require(row["status"] not in ("queued", "running"), "正在检测，请等待完成后再重测", 409)
        run = present(row)
        require(run["result"] and run["result"].get("models"), "该记录尚无检测结果，无法局部重测", 409)
        groups = g.data.get("groups")
        require(isinstance(groups, list) and 0 < len(groups) <= len(PROBE_GROUPS) and
                all(isinstance(group, str) for group in groups), "请至少勾选一个检测项")
        require(len(set(groups)) == len(groups) and set(groups) <= set(PROBE_LABELS), "检测项不正确")
        available = set(rerun_groups(run["kind"], run["protocol"], run["policy"], run["result"]))
        require(set(groups) <= available, "所选检测项不在该记录中")
        kind, protocol, url = run["kind"], run["protocol"], run["url"]
        entry = bench.find(g.user["id"], run_id=run_id)
        if not entry:
            entry = bench.find(g.user["id"], kind=kind, protocol=protocol, url=url)
        if entry:
            channel = replace(entry, name=run.get("channel_name") or entry.name,
                              models=tuple(run["models"]), url=url,
                              mapping=dict(run.get("mappings") or {}))
        else:
            supplied = g.data.get("key")
            require(isinstance(supplied, str) and re.fullmatch(r"[!-~]+", supplied) and supplied not in url,
                    "该渠道密钥已清除，请到「测试记录」点击重测并重新填写密钥", 409)
            channel = Channel(g.user["id"], g.token, run.get("channel_name") or CATALOG[kind]["name"],
                              kind, protocol, url, tuple(run["models"]), supplied,
                              gateway=not is_official_url(kind, protocol, url),
                              mapping=dict(run.get("mappings") or {}))
        snapshot = effective_policy({**CATALOG[kind]["policy"], **run["policy"]}, protocol)
        details = json.loads(row["details"]) if row["details"] else []
        owner = g.user["id"]
        g.db.execute("BEGIN IMMEDIATE")
        current = g.db.execute("SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()
        require(current and current["status"] not in ("queued", "running"),
                "正在检测，请等待完成后再重测", 409)
        busy = g.db.execute("SELECT owner FROM runs WHERE status IN ('running','queued')").fetchall()
        require(len(busy) < 16 and sum(item["owner"] == owner for item in busy) < 12,
                "测试队列已满，请稍后再试", 429)
        g.db.execute("UPDATE runs SET status='queued', progress=NULL, reviewed=NULL, note='' WHERE id=?",
                     (run_id,))
        g.db.commit()
        workers.submit(execute, run_id, channel, snapshot, groups,
                       {"result": run["result"], "details": details})
        return {"ok": True, "id": run_id, "groups": groups}

    @app.post("/api/retest")
    def retest():
        run_id = identifier()
        row = g.db.execute("SELECT * FROM runs WHERE id=? AND owner=?",
                           (run_id, g.user["id"])).fetchone()
        require(row, "测试记录不存在", 404)
        require(row["status"] not in ("queued", "running"), "正在检测，请等待完成后再重测", 409)
        run = present(row)
        kind, protocol, url = run["kind"], run["protocol"], run["url"]
        entry = bench.find(g.user["id"], run_id=run_id)
        if not entry:
            entry = bench.find(g.user["id"], kind=kind, protocol=protocol, url=url)
        if entry:
            channel = replace(entry, name=run.get("channel_name") or entry.name,
                              models=tuple(run["models"]), url=url,
                              mapping=dict(run.get("mappings") or {}))
        else:
            supplied = g.data.get("key")
            if not (isinstance(supplied, str) and re.fullmatch(r"[!-~]+", supplied)
                    and supplied not in url):
                message = "该渠道密钥已清除，请重新填写密钥后重测"
                raise HTTPException(description=message, response=make_response(
                    jsonify(error=message, need_key=True), 409))
            channel = Channel(g.user["id"], g.token, run.get("channel_name") or CATALOG[kind]["name"],
                              kind, protocol, url, tuple(run["models"]), supplied,
                              gateway=not is_official_url(kind, protocol, url),
                              mapping=dict(run.get("mappings") or {}))
        snapshot = effective_policy(policies().get(kind, CATALOG[kind]["policy"]), protocol)
        owner = g.user["id"]
        g.db.execute("BEGIN IMMEDIATE")
        current = g.db.execute("SELECT status FROM runs WHERE id=?", (run_id,)).fetchone()
        require(current and current["status"] not in ("queued", "running"),
                "正在检测，请等待完成后再重测", 409)
        busy = g.db.execute("SELECT owner FROM runs WHERE status IN ('running','queued')").fetchall()
        require(len(busy) < 16 and sum(item["owner"] == owner for item in busy) < 12,
                "测试队列已满，请稍后再试", 429)
        g.db.execute("UPDATE runs SET status='queued', result=NULL, details=NULL, progress=NULL, "
                     "reviewed=NULL, note='', policy=? WHERE id=?", (json.dumps(snapshot), run_id))
        g.db.commit()
        workers.submit(execute, run_id, channel, snapshot)
        return {"ok": True, "id": run_id}

    @app.post("/api/delete")
    def delete_run():
        run_id = identifier()
        row = g.db.execute("SELECT status FROM runs WHERE id=? AND (? OR owner=?)",
                           (run_id, g.admin, g.user["id"])).fetchone()
        require(row, "测试记录不存在", 404)
        require(row["status"] not in ("queued", "running"), "正在检测，请等待完成后再删除", 409)
        g.db.execute("DELETE FROM runs WHERE id=? AND (? OR owner=?)", (run_id, g.admin, g.user["id"]))
        return {"ok": True}

    @app.get("/api/run/<int:run_id>")
    def run_detail(run_id):
        require(0 < run_id < 2**63)
        row = g.db.execute("SELECT * FROM runs WHERE id=? AND (? OR owner=?)",
                           (run_id, g.admin, g.user["id"])).fetchone()
        require(row, "测试记录不存在", 404)
        return jsonify(run=present(row, raw=request.args.get("lite") != "1"))

    def submit(channel):
        owner = channel.owner
        g.db.execute("BEGIN IMMEDIATE")
        busy = g.db.execute("SELECT owner FROM runs WHERE status IN ('running','queued')").fetchall()
        require(len(busy) < 16 and sum(row["owner"] == owner for row in busy) < 12,
                "测试队列已满，请稍后再试", 429)
        snapshot = effective_policy(policies().get(channel.kind, CATALOG[channel.kind]["policy"]),
                                    channel.protocol)
        run_id = g.db.execute("INSERT INTO runs(owner,kind,protocol,model,host,url,created,policy,status,"
                              "channel_name,models,connection_mode,mappings) VALUES(?,?,?,?,?,?,?,?,'queued',?,?,?,?)",
                              (owner, channel.kind, channel.protocol, channel.models[0],
                               urlsplit(channel.url).hostname, channel.url, now(), json.dumps(snapshot),
                               channel.name, json.dumps(channel.models),
                               "兼容网关" if channel.gateway else "官方直连",
                               json.dumps(channel.mapping, ensure_ascii=False))).lastrowid
        g.db.commit()
        workers.submit(execute, run_id, channel, snapshot)
        return run_id

    @app.post("/api/review")
    def review():
        admin_only()
        status = text("status")
        note = g.data.get("note", "")
        require(status in ("approved", "rejected") and isinstance(note, str) and len(note) <= 500)
        changed = g.db.execute("UPDATE runs SET status=?,note=?,reviewed=? WHERE id=? AND status='pending'",
                               (status, note, now(), identifier())).rowcount
        require(changed, "此任务不在待审队列中", 409)
        return {"ok": True}

    def owned(run_id):
        require(0 < run_id < 2**63)
        row = g.db.execute("SELECT * FROM runs WHERE id=? AND (? OR owner=?)",
                           (run_id, g.admin, g.user["id"])).fetchone()
        require(row and row["result"] and row["status"] not in ("queued", "running"), "报告不存在", 404)
        return row

    @app.post("/api/share")
    @app.post("/api/revoke")
    def share():
        g.db.execute("BEGIN IMMEDIATE")
        row = owned(identifier())
        token = secrets.token_urlsafe(32) if request.path == "/api/share" else None
        g.db.execute("UPDATE runs SET share=?,expires=? WHERE id=?",
                     (digest(token) if token else None, int(time.time()) + 604800, row["id"]))
        g.db.commit()
        return {"ok": True, "url": f"/s/{token}" if token else None}

    def detail_context(row, admin=False, public=False, rerun_owner=False):
        run = present(row, raw=True)
        requests_by_model = {item["model"]: item.get("requests", [])
                             for item in run.pop("requests", [])}
        for records in requests_by_model.values():
            for record in records:
                if isinstance(record, dict):
                    record.setdefault("stage", "请求")
                    record.setdefault("method", "POST")
                    record.setdefault("url", "")
                    record.setdefault("request_headers", {})
                    record.setdefault("request_body", "")
                    record.setdefault("response_headers", {})
                    record.setdefault("response_body", "")
        mappings = run.get("mappings") or {}
        result = run.get("result")
        results = (result or {}).get("models") or []
        result_by_model = {item["model"]: item for item in results}
        done = len(results)
        models = []
        for index, model in enumerate(run["models"]):
            item = result_by_model.get(model)
            if item:
                state = "passed" if item["passed"] else "failed"
            elif run["status"] in ("queued", "running"):
                state = "running" if index == done else "waiting"
            else:
                state = "skipped"
            warnings = sum(bool(check.get("warning")) for check in item["checks"]) if item else 0
            checks = item["checks"] if item else []
            skipped = sum(bool(check.get("skipped")) for check in checks)
            checks_passed = sum(bool(check.get("ok")) and not check.get("skipped") for check in checks)
            checks_failed = sum(not check.get("ok") and not check.get("skipped") for check in checks)
            models.append({"index": index, "model": model, "mapping": mappings.get(model),
                           "result": item, "requests": requests_by_model.get(model, []),
                           "state": state, "warnings": warnings,
                           "checks_passed": checks_passed, "checks_failed": checks_failed,
                           "checks_skipped": skipped, "checks_total": len(checks)})
        if public:
            run["username"] = ""
            run["note"] = ""
        protocol_name = PROTOCOLS.get(run["protocol"], run["protocol"]).split(" (")[0]
        probe_groups = []
        if not public and results:
            available = set(rerun_groups(run["kind"], run["protocol"], run["policy"], run["result"]))
            probe_groups = [(key, label) for key, label in PROBE_GROUPS if key in available]
        return dict(run=run, channel=CATALOG[row["kind"]], models=models,
                    admin=admin and not public, public=public, protocol_name=protocol_name,
                    probe_groups=probe_groups, rerun_owner=rerun_owner and not public,
                    passed=sum(item["state"] == "passed" for item in models),
                    warnings=sum(item["warnings"] for item in models))

    def export_report(row):
        context = detail_context(row, public=True)
        transcripts = {item["model"]: item["requests"] for item in context["models"]}
        return render_template("report.html", **context, transcripts=transcripts)

    @app.get("/api/export/<int:run_id>")
    def export(run_id):
        response = make_response(export_report(owned(run_id)))
        response.headers["Content-Disposition"] = f'attachment; filename="inspection-{run_id}.html"'
        return response

    @app.get("/runs/<int:run_id>")
    def run_page(run_id):
        token = digest(request.cookies.get(COOKIE, ""))
        user = g.db.execute(
            "SELECT id,username,role FROM users JOIN sessions ON users.id=sessions.owner "
            "WHERE token=? AND active=1 AND expires>?", (token, time.time())).fetchone()
        if not user:
            return redirect("/")
        is_admin = user["role"] == "admin"
        row = g.db.execute("SELECT runs.*, username FROM runs JOIN users ON runs.owner=users.id "
                           "WHERE runs.id=? AND (? OR runs.owner=?)",
                           (run_id, is_admin, user["id"])).fetchone()
        if not row:
            require(False, "测试记录不存在", 404)
        return render_template("detail.html", **detail_context(
            row, admin=is_admin, rerun_owner=row["owner"] == user["id"]))

    @app.get("/s/<token>")
    def public(token):
        row = g.db.execute("SELECT runs.*, username FROM runs JOIN users ON runs.owner=users.id "
                           "WHERE runs.share=? AND runs.expires>?",
                           (digest(token), time.time())).fetchone()
        require(row, "报告链接已失效", 404)
        return render_template("detail.html", **detail_context(row, public=True))

    return app
