"""命令行入口：python3 -m qudao <run|serve|validate|report|probes>"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sys

from . import __version__, report, runner, validate
from .probes import DEFAULT_ORDER, PROBES


def load_config(path: str) -> dict:
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def main(argv=None):
    p = argparse.ArgumentParser(prog="qudao", description="上游渠道模型质量测试")
    p.add_argument("--version", action="version", version=f"qudao {__version__}")
    sub = p.add_subparsers(dest="cmd", required=True)

    r = sub.add_parser("run", help="执行测试并生成报告")
    r.add_argument("-c", "--config", default="config/channels.json")
    r.add_argument("-o", "--out", help="输出目录，默认 reports/<时间>")
    r.add_argument("-p", "--probes", help="逗号分隔的探针，默认全部；可选: " + ",".join(DEFAULT_ORDER))
    r.add_argument("--channel", action="append", help="只测指定渠道（可重复）")
    r.add_argument("--model", action="append", help="只测指定模型（可重复）")
    r.add_argument("--parallel", type=int, default=4, help="同时测试的目标数")
    r.add_argument("--requests", type=int, help="覆盖压测请求数")
    r.add_argument("--concurrency", type=int, help="覆盖压测并发")
    r.add_argument("--fail-under", type=float, metavar="SCORE", help="任一目标总分低于该值时以退出码 1 结束（便于 CI）")
    r.add_argument("--no-validate", action="store_true", help="跳过运行前的配置校验")
    r.add_argument("-q", "--quiet", action="store_true")

    v = sub.add_parser("validate", help="只校验配置文件，不发请求")
    v.add_argument("-c", "--config", default="config/channels.json")
    v.add_argument("--strict", action="store_true", help="有警告也返回退出码 1")

    s = sub.add_parser("serve", help="启动本地 Web 控制台")
    s.add_argument("-c", "--config", default="config/channels.json", help="默认配置文件")
    s.add_argument("--host", default="127.0.0.1", help="监听地址，默认只允许本机")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--reports", default="reports", help="报告目录")
    s.add_argument("--open-browser", action="store_true", help="启动后自动打开浏览器")
    s.add_argument("--allow-remote", action="store_true",
                   help="允许监听非本机地址（对外必须同时设置 --password，否则拒绝启动）")
    s.add_argument("--password", help="远程同事的访问密码，也可用环境变量 QUDAO_PASSWORD；本机无需密码")
    s.add_argument("--public-url", default="", help="分享链接用的对外地址，如 http://1.2.3.4:8765；默认自动取内网 IP")

    g = sub.add_parser("report", help="用已有 results.json 重新生成 HTML")
    g.add_argument("dir")

    sub.add_parser("probes", help="列出所有探针")

    a = p.parse_args(argv)
    if a.cmd == "serve":
        from .web import serve
        conf = os.path.abspath(a.config)
        return serve(host=a.host, port=a.port, config_dir=os.path.dirname(conf) or ".",
                     reports_dir=a.reports,
                     default_config=os.path.basename(conf) if os.path.exists(conf) else None,
                     open_browser=a.open_browser, allow_remote=a.allow_remote, public_url=a.public_url,
                     password=a.password)
    if a.cmd == "probes":
        for pid in DEFAULT_ORDER:
            print(f"{pid:10} {PROBES[pid].name:8} {PROBES[pid].description}")
        return 0
    if a.cmd == "report":
        path = os.path.join(a.dir, "results.json")
        if not os.path.exists(path):
            print(f"找不到 {path}", file=sys.stderr)
            return 2
        report.from_results(path, os.path.join(a.dir, "report.html"))
        print(os.path.join(a.dir, "report.html"))
        return 0
    if a.cmd == "validate":
        try:
            cfg = load_config(a.config)
        except (OSError, ValueError) as e:
            print(f"读取配置失败: {e}", file=sys.stderr)
            return 2
        issues = validate.validate_config(cfg)
        if issues:
            print(validate.format_issues(issues))
        else:
            print("配置没有发现问题")
        bad = any(lv == "error" for lv, _ in issues) or (a.strict and issues)
        return 1 if bad else 0

    try:
        cfg = load_config(a.config)
    except (OSError, ValueError) as e:
        print(f"读取配置失败: {e}", file=sys.stderr)
        return 2
    issues = [] if a.no_validate else validate.validate_config(cfg)
    if issues and not a.quiet:
        print(validate.format_issues(issues))
    if any(lv == "error" for lv, _ in issues):
        print("配置有错误，已停止。可用 python3 -m qudao validate -c <配置> 查看详情", file=sys.stderr)
        return 2

    load = cfg.setdefault("probes", {}).setdefault("load", {})
    if a.requests:
        load["requests"] = a.requests
    if a.concurrency:
        load["concurrency"] = a.concurrency
    out = a.out or os.path.join("reports", datetime.datetime.now().strftime("%Y%m%d-%H%M%S"))
    probes = a.probes.split(",") if a.probes else None
    log = (lambda *_: None) if a.quiet else (lambda m: print(m, flush=True))
    try:
        summary = runner.run(cfg, out, probes, a.channel, a.model, a.parallel, log)
    except ValueError as e:
        print(f"启动失败: {e}", file=sys.stderr)
        return 2
    report.write(summary, os.path.join(out, "report.html"))
    print("\n== 结果 ==")
    for res in sorted(summary["results"], key=lambda x: -x["score"]["total"]):
        s = res["score"]
        fails = sum(1 for c in res["checks"] if c["status"] == "fail")
        print(f'{s["grade"]}  {s["total"]:5}  {res["channel"]} / {res["model"]}  失败 {fails} 项')
    print(f"\n报告: {os.path.abspath(os.path.join(out, 'report.html'))}")
    print(f"明细: {os.path.abspath(os.path.join(out, 'requests.jsonl'))}")
    if a.fail_under is not None:
        low = [f'{r["channel"]} / {r["model"]} = {r["score"]["total"]}' for r in summary["results"]
               if r["score"]["total"] < a.fail_under]
        if low:
            print(f"低于 {a.fail_under} 分: {', '.join(low)}", file=sys.stderr)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
