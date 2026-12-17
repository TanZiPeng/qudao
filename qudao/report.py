"""根据 results.json 生成单文件 HTML 报告（内联 SVG 图表，无外部依赖，可离线打开）。"""
from __future__ import annotations

import html
import json

from . import fingerprints

COLORS = {"pass": "#16a34a", "warn": "#d97706", "fail": "#dc2626", "error": "#7c3aed", "skip": "#9ca3af"}
LABEL = {"pass": "通过", "warn": "警告", "fail": "失败", "error": "异常", "skip": "跳过"}
GRADE_COLOR = {"A": "#16a34a", "B": "#65a30d", "C": "#d97706", "D": "#dc2626", "-": "#9ca3af"}


def e(s) -> str:
    return html.escape(str(s if s is not None else ""))


def score_color(v):
    if v is None:
        return "#e5e7eb"
    return "#16a34a" if v >= 90 else "#65a30d" if v >= 75 else "#d97706" if v >= 60 else "#dc2626"


def metric(r, cid, key):
    for c in r["checks"]:
        if c["id"] == cid:
            return c.get("metrics", {}).get(key)
    return None


def bar_chart(title, labels, series, unit="", max_v=None):
    """series: [(name, color, [values])]；水平分组柱状图。宽度用百分比，跟随容器自适应。"""
    row_h, bar_h, left, width = 20 * len(series) + 16, 18, 260, 880
    vals = [v for _, _, vs in series for v in vs if v is not None]
    top = max_v or (max(vals) * 1.1 if vals else 1) or 1
    h = row_h * len(labels) + 46
    out = [f'<svg viewBox="0 0 {left + width + 80} {h}" class="chart"><text x="0" y="16" class="ct">{e(title)}</text>']
    for i, lab in enumerate(labels):
        y0 = 30 + i * row_h
        out.append(f'<text x="{left - 8}" y="{y0 + row_h / 2}" text-anchor="end" class="cl">{e(lab)}</text>')
        for j, (_, color, vs) in enumerate(series):
            v = vs[i]
            w = 0 if v is None else max(1, width * v / top)
            y = y0 + j * 20
            out.append(f'<rect x="{left}" y="{y}" width="{w:.1f}" height="{bar_h}" rx="3" fill="{color}"/>')
            out.append(f'<text x="{left + w + 4:.1f}" y="{y + 12}" class="cv">{"-" if v is None else f"{v:g}{unit}"}</text>')
    legend_x = left
    for name, color, _ in series:
        out.append(f'<rect x="{legend_x}" y="{h - 10}" width="10" height="10" fill="{color}"/>'
                   f'<text x="{legend_x + 14}" y="{h - 1}" class="cl">{e(name)}</text>')
        legend_x += 14 + 12 * len(name) + 20
    out.append("</svg>")
    return "".join(out)


REPORT_CSS = ''':root{
  --ink:#0f172a; --muted:#667085; --subtle:#98a2b3; --line:#e4e8f1; --line-2:#eef1f8;
  --bg:#f4f6fb; --card:#fff; --primary:#4f46e5;
}
*{box-sizing:border-box}
body{margin:0;padding:28px 24px 64px;color:var(--ink);background:var(--bg);
  font:14.5px/1.6 -apple-system,BlinkMacSystemFont,"SF Pro Text","PingFang SC","Microsoft YaHei",sans-serif;
  -webkit-font-smoothing:antialiased;max-width:1320px;margin-left:auto;margin-right:auto}
h1{margin:0 0 6px;font-size:25px;letter-spacing:-.4px}
h2{margin:34px 0 12px;font-size:16px;letter-spacing:-.1px;display:flex;align-items:center;gap:9px}
h2::before{content:"";width:4px;height:17px;border-radius:2px;background:linear-gradient(180deg,#6366f1,#0ea5e9)}
h3{font-size:14px;margin:22px 0 10px;padding-top:14px;border-top:1px solid var(--line)}
h3 small{color:var(--muted);font-weight:400;font-size:12px;margin-left:6px}
small{color:var(--muted);font-weight:normal}
a{color:var(--primary);text-decoration:none} a:hover{text-decoration:underline}

/* 卡片式表格 */
table{border-collapse:separate;border-spacing:0;width:100%;margin:10px 0;background:var(--card);
  border:1px solid var(--line);border-radius:14px;overflow:hidden;box-shadow:0 1px 2px rgba(15,23,42,.04)}
th,td{padding:10px 12px;text-align:center;font-size:13px;border-bottom:1px solid var(--line-2);vertical-align:middle}
th{background:#f8f9fd;color:var(--muted);font-weight:600;font-size:12px;letter-spacing:.2px;white-space:nowrap}
tr:last-child td{border-bottom:0}
tbody tr:hover td,table tr:hover td{background:#fbfcff}
.l{text-align:left}

/* 徽章：统一用 inline-flex，杜绝被折行 */
.b,.grade,.risk-lv,.dot{display:inline-flex;align-items:center;justify-content:center;white-space:nowrap;flex:none}
.b{color:#fff;border-radius:6px;padding:2px 9px;font-size:12px;font-weight:650}
.grade{color:#fff;border-radius:7px;padding:2px 10px;font-weight:750;font-size:12.5px;min-width:30px;height:23px;line-height:1}
.grade .gate{margin-left:3px;font-weight:400;opacity:.85}
.risk-lv{border-radius:999px;padding:2px 11px;font-size:11.5px;font-weight:650;height:22px}
.dot{width:13px;height:13px;border-radius:50%;display:inline-block}

/* 检查矩阵 */
.m th.v{width:54px;min-width:54px;padding:9px 6px;font-size:11.5px;color:var(--muted)}
.m th.l{min-width:96px} .m th.l + th.l{min-width:190px}
.m td{padding:8px 10px}
.m tr:nth-child(2n) td{background:#fbfcff}
.mxlegend{display:flex;flex-wrap:wrap;gap:8px 14px;margin:10px 0 0;padding:10px 14px;
  background:var(--card);border:1px solid var(--line);border-radius:12px;font-size:12px;color:var(--muted)}
.mxleg{display:inline-flex;align-items:center;gap:7px;white-space:nowrap}
.mxleg b{display:inline-flex;align-items:center;justify-content:center;width:19px;height:19px;flex:none;
  border-radius:6px;background:var(--primary-soft);color:var(--primary-ink);font-size:11px;font-weight:700}

/* 图表 */
.chart{width:100%;max-width:1180px;display:block;margin:6px 0 18px;background:var(--card);
  border:1px solid var(--line);border-radius:14px;padding:14px 16px;box-shadow:0 1px 2px rgba(15,23,42,.04)}
.ct{font-weight:700;font-size:14.5px;fill:var(--ink)}
.cl{font-size:12.5px;fill:#475467}
.cv{font-size:12px;fill:#344054;font-weight:600}
.legend{margin:14px 0 0;font-size:12.5px;color:var(--muted)}
.legend span{margin-right:16px;display:inline-flex;align-items:center;gap:6px}

details summary{cursor:pointer;color:var(--primary);margin:6px 0;font-size:13px;font-weight:600}
pre{background:#0b1220;color:#d7e0f5;border-radius:12px;padding:14px 16px;overflow:auto;max-height:420px;
  font:12px/1.65 ui-monospace,SFMono-Regular,Menlo,monospace}
.na{color:#b45309;background:#fffbeb;border:1px solid #fde68a;border-radius:6px;padding:1px 7px;font-size:11.5px;white-space:nowrap}
.thmiss{margin-left:4px;color:#b45309;background:#fef3c7;border-radius:4px;padding:0 4px;font-size:10px;font-weight:700}
.note{color:var(--muted);font-size:12.5px;margin:6px 0 0;padding:9px 13px;background:#f8f9fd;
  border:1px solid var(--line);border-radius:10px;display:block}
@media(max-width:640px){body{padding:16px 10px 40px}th,td{padding:8px 7px;font-size:12px}}
'''


def build(summary: dict) -> str:
    res = summary["results"]
    cats = summary["categories"]
    # 只显示至少有一个目标有分数的类别；只跑了 upstream 这类不计分探针时，空列全藏掉
    visible_cats = {k: v for k, v in cats.items() if k != "provider"
                    and any(r["score"]["categories"].get(k) is not None for r in res)}
    names = [f'{r["channel"]} / {r["model"]}' for r in res]
    by_name = dict(zip(names, res))
    anchor = {id(r): i for i, r in enumerate(res)}

    # 总览表
    rows = []
    for n, r in sorted(zip(names, res), key=lambda x: -x[1]["score"]["total"]):
        s = r["score"]
        cells = "".join(f'<td style="background:{score_color(s["categories"].get(k))}22">{"-" if s["categories"].get(k) is None else s["categories"][k]}</td>' for k in visible_cats)
        fails = sum(1 for c in r["checks"] if c["status"] == "fail")
        rate = metric(r, "load.success", "rate")
        ttft = metric(r, "load.ttft", "ttft_p50")
        gate = '<span class="gate" title="存在静默丢参或成功率不足，等级最高 C">!</span>' if s.get("hard_gate") else ""
        up = fingerprints.summary_from_checks(r["checks"])  # 有上游指纹时优先展示它（看的是中转背后的真实来源）
        prov = up["label"] if up else (metric(r, "provider.platform", "platform_label") or "-")
        prov_title = up["detail"] if up else ""
        risk = s.get("risk") or {}
        rcolor = "#dc2626" if risk.get("score", 0) >= 55 else "#d97706" if risk.get("score", 0) >= 25 else "#059669"
        risk_cell = (f'<td><span class="risk-lv" style="background:{rcolor}22;color:{rcolor};border:1px solid {rcolor}55" title="{e("；".join(risk.get("evidence") or []))}">'
                     f'{e(risk.get("level") or "-")}</span></td>')
        rows.append(f'<tr><td class="l"><a href="#t{anchor[id(r)]}">{e(n)}</a></td><td>{e(r["protocol"])}</td>'
                    f'<td title="{e(prov_title)}" style="{"color:#b45309;font-weight:600" if up and up["mixed"] else ""}">{e(prov)}</td>'
                    f'<td><span class="grade" style="background:{GRADE_COLOR[s["grade"]]}">{s["grade"]}</span>{gate}</td>'
                    f'<td><b>{s["total"]}</b></td>{risk_cell}{cells}<td>{"-" if rate is None else f"{rate:.1%}"}</td>'
                    f'<td>{"-" if ttft is None else f"{ttft}s"}</td><td style="color:#dc2626">{fails or ""}</td></tr>')
    overview = (f'<table><tr><th class="l">渠道 / 模型</th><th>协议</th><th>上游归属</th><th>等级</th><th>总分</th><th>掺水风险</th>'
                + "".join(f"<th>{e(v)}</th>" for v in visible_cats.values())
                + "<th>成功率</th><th>TTFT p50</th><th>失败项</th></tr>" + "".join(rows) + "</table>")
    if not visible_cats:
        overview += '<p class="note">本次只跑了不计分的探针（如 upstream），所以没有等级和各类得分；结论见下方"上游来源判定"和详情。</p>'

    # 上游来源判定：upstream 探针的结论单独成表
    up_rows = []
    for n, r in zip(names, res):
        up = fingerprints.summary_from_checks(r["checks"])
        if not up:
            continue
        c = {x["id"]: x for x in r["checks"]}
        mix = "、".join(f'{x["label"]} {x["pct"]:.0%}' for x in up["mix"]) or "-"
        inj = c.get("upstream.injected", {})
        exp = c.get("upstream.expect", {})
        conf = "-" if up["confidence"] is None else f'{up["confidence"]:.0%}'
        up_rows.append(
            f'<tr><td class="l"><a href="#t{anchor[id(r)]}">{e(n)}</a></td><td><b>{e(up["label"])}</b></td><td>{conf}</td>'
            f'<td class="l">{e(mix)}</td>'
            f'<td><span class="b" style="background:{COLORS.get(inj.get("status"), "#9ca3af")}">{LABEL.get(inj.get("status"), "-")}</span></td>'
            f'<td><span class="b" style="background:{COLORS.get(exp.get("status"), "#9ca3af")}">{LABEL.get(exp.get("status"), "-")}</span></td>'
            f'<td class="l">{e(up["detail"])}</td></tr>')
    upstream_html = ("<h2>上游来源判定</h2><table><tr><th class='l'>渠道 / 模型</th><th>判定</th><th>置信度</th>"
                     "<th class='l'>抽样占比</th><th>注入提示</th><th>与声明一致</th><th class='l'>证据</th></tr>"
                     + "".join(up_rows) + "</table>") if up_rows else ""

    # 关键指标：分数之外，这些数字最能看出渠道做了什么
    def fmt(v, f="{:.2f}", suffix="", probe=""):
        if v is not None:
            if isinstance(v, bool):
                return "是" if v else "否"
            return f.format(v) + suffix
        # 没数据时直接告诉你缺哪个探针，而不是干巴巴一个"未测"
        return f'<span class="na" title="该指标由 {probe} 探针产出，本次未运行">缺 {probe}</span>'

    # 每列标出来源探针，整列没数据时给出"为什么空"的提示
    columns = [
        ("成功率", "load.success", "rate", "{:.1%}", "", "load"),
        ("TTFT p50", "load.ttft", "ttft_p50", "{:.2f}", "s", "load"),
        ("TTFT p90", "load.ttft", "ttft_p90", "{:.2f}", "s", "load"),
        ("速度 tok/s", "load.tps", "tps_p50", "{:.0f}", "", "load"),
        ("input 计量比", "billing.input_delta", "ratio", "{:.2f}", "", "billing"),
        ("缓存命中", "cache.hit", "hit_ratio", "{:.0%}", "", "cache"),
        ("思考 token", "reasoning.signal", "reasoning_tokens", "{:.0f}", "", "reasoning"),
        ("上报 input", "longctx.needle", "reported_input", "{:.0f}", "", "longctx"),
        ("多轮记忆", "multiturn.memory", "recalled_round3", "", "", "multiturn"),
        ("知识截止", "cutoff.knowledge", "newest_correct_year", "{:.0f}", "", "cutoff"),
        ("输出上限", "limits.max_tokens", "output_tokens", "{:.0f}", "", "limits"),
    ]
    probe_set = set(summary.get("probes") or [])
    heads = ['<th class="l">目标</th>']
    hints = []
    for title, cid, key, f, suffix, probe in columns:
        has = any(metric(r, cid, key) is not None for r in res)
        flag = "" if has else '<span class="thmiss">缺</span>'
        heads.append(f'<th title="来源探针：{probe}">{e(title)}{flag}</th>')
        if not has:
            hints.append((title, probe))

    mrows = []
    for n, r in zip(names, res):
        fake = metric(r, "load.tps", "fake_stream")
        total_ok = metric(r, "load.success", "success")
        cells = []
        for title, cid, key, f, suffix, probe in columns:
            cells.append(f'<td>{fmt(metric(r, cid, key), f, suffix, probe)}</td>')
        fake_cell = f'<td>{fmt(fake, "{:.0f}", "", "load")}{"" if fake in (None, 0) else f" / {total_ok or 0}"}</td>'
        mrows.append(f'<tr><td class="l">{e(n)}</td>' + "".join(cells) + fake_cell + "</tr>")
    metrics_html = ('<table><tr>' + "".join(heads)
                     + '<th title="来源探针：load">假流式 / 成功<span class="thmiss">缺</span></th></tr>'
                     + "".join(mrows) + "</table>")
    if hints:
        miss = sorted({p for _, p in hints})
        why = ("这些指标需要压测/缓存/思考/长上下文探针才会产生，通常也最慢、最费 token。"
               if set(miss) & {"load", "cache", "reasoning", "longctx"} else "")
        metrics_html += (f'<span class="note"><b>为什么有“缺 X”：</b>本次运行只跑了 '
                         f'{e("、".join(probe_set)) or "（未知）"}；上表标 <b>缺 load/cache/…</b> 的列需要对应探针。'
                         f'{why}在控制台点“全选”或勾上这些探针重跑即可补齐。</span>')

    charts = bar_chart("综合得分", names, [("总分", "#2563eb", [r["score"]["total"] for r in res])], max_v=100)
    if any(metric(r, "load.ttft", "ttft_p50") is not None for r in res):
        charts += bar_chart("首字延迟 TTFT（秒，越短越好）", names, [
            ("p50", "#0891b2", [metric(r, "load.ttft", "ttft_p50") for r in res]),
            ("p90", "#f59e0b", [metric(r, "load.ttft", "ttft_p90") for r in res])], "s")
        charts += bar_chart("输出速度（tok/s，越高越好）", names,
                            [("p50", "#16a34a", [metric(r, "load.ttft", "tps_p50") for r in res])])

    # 关键问题
    issues = []
    for n, r in zip(names, res):
        for c in r["checks"]:
            if c["status"] in ("fail", "error"):
                issues.append(f'<tr><td class="l">{e(n)}</td><td><span class="b" style="background:{COLORS[c["status"]]}">{LABEL[c["status"]]}</span></td>'
                              f'<td class="l">{e(c["name"])}</td><td class="l">{e(c["detail"])}</td></tr>')
    issues_html = ('<table><tr><th class="l">目标</th><th>状态</th><th class="l">检查项</th><th class="l">说明</th></tr>'
                   + "".join(issues) + "</table>") if issues else "<p>没有失败项。</p>"

    # 检查矩阵
    order, seen = [], set()
    for r in res:
        for c in r["checks"]:
            if c["id"] not in seen:
                seen.add(c["id"])
                order.append((c["id"], c["name"], c["category"]))
    # 列多、模型名长，旋转表头必然溢出；改用序号列 + 图例
    head = "".join(f'<th class="v">{i + 1}</th>' for i in range(len(names)))
    mrows = []
    for cid, cname, cat in order:
        tds = []
        for r in res:
            c = next((x for x in r["checks"] if x["id"] == cid), None)
            if c is None:
                tds.append("<td></td>")
            else:
                tds.append(f'<td title="{e(c["detail"])}"><span class="dot" style="background:{COLORS[c["status"]]}"></span></td>')
        mrows.append(f'<tr><td class="l">{e(cats.get(cat, cat))}</td><td class="l">{e(cname)}</td>{"".join(tds)}</tr>')
    legend_html = "".join(
        f'<span class="mxleg"><b>{i + 1}</b>{e(n)}</span>' for i, n in enumerate(names))
    body_rows = "".join(mrows)
    matrix = ('<div class="mxlegend">' + legend_html + '</div>'
              '<div class="table-wrap"><table class="m"><tr><th class="l">类别</th><th class="l">检查项</th>'
              + head + '</tr>' + body_rows + '</table></div>')

    # 基线对比：基线通过、目标没通过的项
    cmp_rows = []
    for n, r in zip(names, res):
        base = r.get("baseline")
        b = by_name.get(base) if base else None
        if not b:
            continue
        bmap = {c["id"]: c for c in b["checks"]}
        for c in r["checks"]:
            bc = bmap.get(c["id"])
            if bc and bc["status"] == "pass" and c["status"] in ("fail", "warn", "error"):
                cmp_rows.append(f'<tr><td class="l">{e(n)}</td><td class="l">{e(base)}</td><td class="l">{e(c["name"])}</td>'
                                f'<td class="l">{e(c["detail"])}</td></tr>')
    baseline_html = (f"<h2>对比基线（官方通过、渠道未通过）· {len(cmp_rows)} 项</h2><table><tr><th class='l'>目标</th><th class='l'>基线</th>"
                     "<th class='l'>检查项</th><th class='l'>渠道表现</th></tr>" + "".join(cmp_rows) + "</table>") if cmp_rows else ""

    # 详情
    details = []
    for i, (n, r) in enumerate(zip(names, res)):
        items = "".join(
            f'<tr><td><span class="b" style="background:{COLORS[c["status"]]}">{LABEL[c["status"]]}</span></td>'
            f'<td class="l">{e(cats.get(c["category"], c["category"]))}</td><td class="l">{e(c["name"])}</td>'
            f'<td class="l">{e(c["detail"])}</td></tr>' for c in r["checks"])
        raw = {c["id"]: c["metrics"] for c in r["checks"] if c.get("metrics")}
        raw_html = (f'<details><summary>原始指标</summary><pre>{e(json.dumps(raw, ensure_ascii=False, indent=2))}</pre></details>'
                    if raw else "")
        note = " · 触发硬门槛（静默丢参/成功率不足）" if r["score"].get("hard_gate") else ""
        details.append(f'<h3 id="t{i}">{e(n)} <small>{e(r["protocol"])} · 等级 {r["score"]["grade"]} · {r["score"]["total"]} 分 · 用时 {r["elapsed_s"]}s{note}</small></h3>'
                       f'<table><tr><th>状态</th><th class="l">类别</th><th class="l">检查项</th><th class="l">说明</th></tr>{items}</table>{raw_html}')

    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>上游渠道测试报告</title>
<style>{REPORT_CSS}</style></head><body>
<h1>上游渠道测试报告</h1>
<p><small>开始 {e(summary["started"])} · 结束 {e(summary["finished"])} · 目标 {len(res)} 个 · 探针 {e(", ".join(summary["probes"]))}</small></p>
<p class="legend">{"".join(f'<span><span class="dot" style="background:{COLORS[k]}"></span> {LABEL[k]}</span>' for k in COLORS)}</p>
<h2>总览</h2>{overview}
{upstream_html}
<p><small>等级：A ≥ 90，B ≥ 75，C ≥ 60，D &lt; 60；存在静默丢参或成功率 &lt; 90% 时最高 C。</small></p>
<h2>关键指标</h2><p><small>假流式 = 内容分块在 0.3s 内全部到达的请求数；input 计量比 = 增加 1000 token 填充后 input_tokens 的实际增量倍数。</small></p>{metrics_html}
<h2>图表</h2>{charts}
<h2>关键问题</h2>{issues_html}
{baseline_html}
<h2>检查矩阵</h2><p><small>鼠标悬停圆点可看说明。</small></p>{matrix}
<h2>详情</h2>{"".join(details)}
</body></html>"""


def write(summary: dict, path: str):
    with open(path, "w", encoding="utf-8") as f:
        f.write(build(summary))


def from_results(results_path: str, out_path: str):
    with open(results_path, encoding="utf-8") as f:
        write(json.load(f), out_path)
