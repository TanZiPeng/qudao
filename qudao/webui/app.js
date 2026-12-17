const TOKEN = document.querySelector('meta[name="qudao-token"]')?.content || "";
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s == null ? "" : s).replace(/[&<>"']/g, c => ({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[c]));
const GRADE_COLOR = {A:"#16a34a", B:"#65a30d", C:"#d97706", D:"#dc2626"};
const COMMON_PROBES = new Set(["basic", "errors", "params", "billing", "stream", "tools", "vision", "fingerprint"]);
let current = null, adhoc = null, mode = "config", activeId = null, timer = null;

function toast(msg, ms = 3600) {
  const t = $("#toast"); t.textContent = msg; t.classList.add("show");
  clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("show"), ms);
}

async function api(path, opts = {}) {
  const r = await fetch(path, opts);
  let j = {};
  try { j = await r.json(); } catch (_) {}
  if (!r.ok) {
    const e = new Error(j.error || ("HTTP " + r.status));
    e.data = j; e.status = r.status; throw e;
  }
  return j;
}

async function boot() {
  try {
    const [{configs, default: def}, {probes}] = await Promise.all([api("/api/configs"), api("/api/probes")]);
    const sel = $("#configSelect");
    sel.innerHTML = configs.length
      ? configs.map(n => `<option value="${esc(n)}">${esc(n)}</option>`).join("")
      : `<option value="">（config/ 下没有 JSON）</option>`;
    if (def) sel.value = def;
    sel.addEventListener("change", () => loadConfig(sel.value));
    renderProbes(probes);
    if (def) await loadConfig(def);
    await refreshHistory();
    setMode("config");
    // 深链接：/#20261204-230237-8277 直接打开某次运行，方便把链接发给同事复看
    const want = decodeURIComponent(location.hash.replace(/^#\/?/, "").trim());
    if (want && /^[A-Za-z0-9._-]+$/.test(want)) {
      await showRun(want);
      // ?tab=report 可直接打开报告页（便于分享链接）
      const tab = new URLSearchParams(location.search).get("tab");
      if (tab === "report" || tab === "log") setSubTab(tab);
      // 自检钩子：?selftab=log 会真实点击该标签，并把结果写入页面标题，便于无头验证
      const st = new URLSearchParams(location.search).get("selftab");
      if (st) {
        setTimeout(() => {
          const btn = [...document.querySelectorAll(".stab")].find(e => e.dataset.stab === st);
          if (btn) btn.click();
          setTimeout(() => {
            const active = document.querySelector(".stab.active")?.dataset.stab || "none";
            document.title = `SELFTAB:${active}:logHidden=${document.querySelector("#stabLog").hidden}`;
          }, 2500);
        }, 600);
      }
    }
  } catch (e) { toast(e.message); }
}

function setMode(m) {
  mode = m;
  document.querySelectorAll(".tab").forEach(el => el.classList.toggle("active", el.dataset.mode === m));
  $("#configMode").hidden = m !== "config";
  $("#adhocMode").hidden = m !== "adhoc";
  if (m === "config") renderIssues(current ? current.issues : []);
  else $("#issues").innerHTML = "";
  updateStart();
}

let view = "start";

function setView(v) {
  view = v;
  document.querySelectorAll(".vtab").forEach(el => el.classList.toggle("active", el.dataset.view === v));
  $("#startPanel").hidden = v !== "start";
  $("#runPanel").hidden = v !== "run";
  if (v === "run") $("#vtabTip").textContent = "按 ← 返回新建测试";
  else $("#vtabTip").textContent = "点左侧历史可切换查看";
}

function enableRunTab(on) {
  const b = $("#vtabRun");
  b.disabled = !on;
  if (!on) setView("start");
}

function updateStart() {
  const running = !!activeId;
  const configErrors = mode === "config" && (current?.issues || []).some(i => i.level === "error");
  const disabled = running || configErrors;
  const label = running ? "测试运行中…" : "开始测试";
  for (const sel of ["#startBtn", "#startBtnTop"]) {
    const btn = $(sel);
    btn.disabled = disabled;
    btn.textContent = label;
  }
  $("#runHint").textContent = running ? "有测试在运行…" : "";
}

async function loadConfig(name) {
  if (!name) return;
  try {
    const cfg = await api("/api/config?name=" + encodeURIComponent(name));
    current = cfg;
    $("#configMeta").textContent = `${cfg.channels.length} 个渠道 · 默认并行 ${cfg.defaults.parallel}`;
    renderChannels(cfg);
    renderModels(cfg);
    if (mode === "config") renderIssues(cfg.issues);
    $("#parallel").value = cfg.defaults.parallel || 4;
    $("#requests").placeholder = cfg.defaults.requests ? ("默认 " + cfg.defaults.requests) : "配置默认";
    $("#concurrency").placeholder = cfg.defaults.concurrency ? ("默认 " + cfg.defaults.concurrency) : "配置默认";
    updateStart();
  } catch (e) { toast(e.message); }
}

function renderChannels(cfg) {
  const box = $("#channels");
  if (!cfg.channels.length) { box.innerHTML = `<div class="empty">配置里没有渠道</div>`; updateChannelCount(); return; }
  box.innerHTML = cfg.channels.map((c, i) => {
    const off = !c.enabled;
    const key = c.key_missing
      ? `<span class="pill warn" title="环境变量 ${esc(c.key_env)} 未设置">缺少 ${esc(c.key_env)}</span>`
      : c.has_key ? `<span class="pill ok">密钥就绪</span>` : `<span class="pill warn">未配置密钥</span>`;
    const models = c.models.length ? `${c.models.slice(0, 2).join("、")}${c.models.length > 2 ? ` +${c.models.length - 2}` : ""}` : "无模型";
    return `<label class="ch ${off ? "off" : ""}" title="${esc(c.name)} · ${esc(c.base_url || "默认地址")}">
      <div class="ch-head"><input type="checkbox" class="ch" value="${esc(c.name)}" ${off ? "disabled" : "checked"} data-i="${i}">
        <div class="ch-title"><span class="ch-name">${esc(c.name)}</span></div>
      </div>
      <div class="ch-url">${esc(c.base_url || "默认地址")}</div>
      <div class="ch-foot"><span class="pill protocol">${esc(c.protocol)}</span><span class="ch-models" title="${esc(c.models.join("、"))}">${esc(models)}</span>${off ? '<span class="pill off">已禁用</span>' : key}</div>
    </label>`;
  }).join("");
  document.querySelectorAll("input.ch").forEach(el => el.addEventListener("change", updateChannelCount));
  updateChannelCount();
}

function updateChannelCount() {
  const all = document.querySelectorAll("input.ch");
  const checked = document.querySelectorAll("input.ch:checked");
  $("#channelCount").textContent = `已选 ${checked.length} / ${all.length}`;
}

function setChannels(on) {
  document.querySelectorAll("input.ch").forEach(el => { if (!el.disabled) el.checked = on; });
  updateChannelCount();
}

function renderModels(cfg) {
  const names = [...new Set(cfg.channels.filter(c => c.enabled).flatMap(c => c.models))];
  $("#models").innerHTML = names.length
    ? names.map(m => `<label class="chip"><input type="checkbox" class="model" value="${esc(m)}" checked><span>${esc(m)}</span></label>`).join("")
    : `<span class="empty">没有可测模型</span>`;
  document.querySelectorAll(".model").forEach(el => el.addEventListener("change", updateModelCount));
  updateModelCount();
}

function updateModelCount() {
  const all = document.querySelectorAll(".model");
  const on = document.querySelectorAll(".model:checked");
  const el = $("#modelCount");
  if (!el) return;
  if (!all.length) { el.textContent = "无模型"; return; }
  el.textContent = `已选 ${on.length} / ${all.length}` +
    (on.length === 0 ? "（全部不选 = 跑该渠道下所有模型）" : "");
}

function setConfigModels(on) {
  document.querySelectorAll(".model").forEach(el => { el.checked = on; });
  updateModelCount();
}

function renderProbes(probes) {
  $("#probes").innerHTML = probes.map(p =>
    `<label class="chip" title="${esc(p.description)}"><input type="checkbox" class="probe" value="${esc(p.id)}" ${COMMON_PROBES.has(p.id) ? "checked" : ""}><span>${esc(p.name)}</span></label>`).join("");
  document.querySelectorAll(".probe").forEach(el => el.addEventListener("change", updateProbeCount));
  updateProbeCount();
}

function setProbes(kind) {
  document.querySelectorAll(".probe").forEach(el => {
    el.checked = kind === "all" || (kind === "common" && COMMON_PROBES.has(el.value));
  });
  updateProbeCount();
}

function updateProbeCount() {
  $("#probeCount").textContent = document.querySelectorAll(".probe:checked").length;
}

function renderIssues(issues) {
  const errs = (issues || []).filter(i => i.level === "error");
  const warns = (issues || []).filter(i => i.level !== "error");
  let html = errs.map(i => `<div class="issue error"><b>错误</b>：${esc(i.message)}</div>`).join("");
  if (warns.length) {
    html += `<details class="warnbox"><summary>配置警告 ${warns.length} 条（不影响开始测试）</summary>${warns.map(i =>
      `<div class="issue warning">${esc(i.message)}</div>`).join("")}</details>`;
  }
  $("#issues").innerHTML = html;
  updateStart();
}

/* ---------- 直连上游 ---------- */
function parseAdhocHeaders() {
  const raw = $("#adhocHeaders").value.trim();
  if (!raw) return {};
  let v;
  try { v = JSON.parse(raw); } catch (_) { throw new Error("额外请求头不是合法 JSON"); }
  if (!v || Array.isArray(v) || typeof v !== "object") throw new Error("额外请求头必须是 JSON 对象");
  return v;
}

function adhocSpec() {
  const base = $("#adhocUrl").value.trim();
  if (!base) throw new Error("请填写上游地址");
  return {
    base_url: base,
    protocol: $("#adhocProtocol").value,
    api_key: $("#adhocKey").value,
    api_version: $("#adhocApiVersion").value.trim(),
    region: $("#adhocRegion").value.trim(),
    access_key: $("#adhocAccessKey").value,
    secret_key: $("#adhocSecretKey").value,
    headers: parseAdhocHeaders(),
    proxy: $("#adhocProxy").value.trim(),
  };
}

function invalidateAdhoc() {
  if (!adhoc) return;
  adhoc = null;
  $("#connectionStatus").innerHTML = `<div class="alert warn">输入已变化，请重新获取模型列表</div>`;
  $("#connectionMeta").innerHTML = "";
  $("#adhocAnalysis").innerHTML = "";
  $("#adhocModels").innerHTML = `<span class="empty">点击“获取模型列表”后显示</span>`;
  updateStart();
}

async function fetchModels() {
  let spec;
  try { spec = adhocSpec(); } catch (e) { return toast(e.message); }
  const btn = $("#fetchModels");
  btn.disabled = true;
  btn.innerHTML = `<span class="spinner"></span> 探测中…`;
  $("#connectionStatus").innerHTML = `<div class="alert info">正在探测协议、拉取模型列表…</div>`;
  try {
    const data = await api("/api/connection/models", {
      method: "POST",
      headers: {"Content-Type": "application/json", "X-Qudao-Token": TOKEN},
      body: JSON.stringify(spec),
    });
    adhoc = {connection: data};
    renderConnection(data);
  } catch (e) {
    adhoc = null;
    $("#connectionStatus").innerHTML = `<div class="alert bad">${esc(e.message)}</div>`;
  } finally {
    btn.disabled = false;
    btn.textContent = "获取模型列表";
    updateStart();
  }
}

function protocolLabel(p) {
  return {
    openai_chat: "OpenAI Chat Completions", openai_responses: "OpenAI Responses",
    anthropic: "Anthropic Messages", gemini: "Gemini generateContent",
    azure_openai: "Azure OpenAI", bedrock: "AWS Bedrock Converse",
  }[p] || p || "-";
}

function renderConnection(data) {
  const models = data.models || [];
  const a = data.analysis || {};
  $("#connectionStatus").innerHTML = data.ok
    ? `<div class="alert ok">已识别协议 <b>${esc(protocolLabel(data.protocol))}</b>，获取到 ${models.length} 个模型。</div>`
    : `<div class="alert bad">未获取到模型列表：${esc(data.error || "未知错误")}。仍可在下方手动填写模型名后测试。</div>`;
  $("#connectionMeta").innerHTML = [
    `协议 ${esc(protocolLabel(data.protocol))}`,
    `地址 ${esc(data.base_url || "-")}`,
    data.path ? `路径 ${esc(data.path)}` : "",
    data.api_version ? `api_version ${esc(data.api_version)}` : "",
    data.region ? `region ${esc(data.region)}` : "",
    data.model_url ? `模型接口 ${esc(data.model_url)}` : "",
  ].filter(Boolean).map(x => `<span class="attempt">${x}</span>`).join("");

  const vendorCounts = {};
  models.forEach(m => { const k = m.vendor_label || "未知"; vendorCounts[k] = (vendorCounts[k] || 0) + 1; });
  const vendors = Object.entries(vendorCounts).map(([k, v]) => `${esc(k)} ×${v}`).join("、");
  const tags = [
    a.official ? `<span class="vbadge" style="background:#dcfce7;color:#166534">官方</span>` : "",
    a.relay ? `<span class="vbadge" style="background:#fffbeb;color:#92400e">中转</span>` : "",
    a.reverse ? `<span class="vbadge" style="background:#fee2e2;color:#991b1b">疑似逆向</span>` : "",
  ].join("");
  let html = `<div class="alert ${a.mixed ? "warn" : "info"}">
    <b>${a.mixed ? "混合资源" : "上游归属"}：${esc(a.platform_label || "无法确定")}</b> ${tags}
    <div class="provider">置信度 ${a.confidence == null ? "-" : Math.round(a.confidence * 100) + "%"}${vendors ? " · 厂商分布：" + vendors : ""}</div>
    <div class="provider">${a.mixed ? esc(a.mixed_detail || "") : esc(a.mixed_detail || a.detail || "")}</div>
  </div>`;
  if (a.suspicious && a.suspicious.length) {
    html += `<div class="alert bad">可疑信号：${a.suspicious.map(esc).join("；")}</div>`;
  }
  if (data.attempts && data.attempts.length) {
    const rows = data.attempts.map(x => `<tr><td>${esc(protocolLabel(x.protocol))}</td><td class="attempt">${esc(x.url)}</td>
      <td>${x.status || "-"}</td><td>${x.count == null ? "-" : x.count}</td><td class="attempt">${esc(x.error || "")}</td></tr>`).join("");
    html += `<details><summary>探测过程（${data.attempts.length} 次）</summary>
      <div class="table-wrap"><table><tr><th>协议</th><th>地址</th><th>状态</th><th>模型数</th><th>错误</th></tr>${rows}</table></div></details>`;
  }
  $("#adhocAnalysis").innerHTML = html;

  $("#adhocModels").innerHTML = models.length
    ? models.map(m => `<label class="chip" title="${esc(m.owned_by || m.provider_name || "")}">
        <input type="checkbox" class="amodel" value="${esc(m.id)}" checked><span>${esc(m.id)}</span>
        <span class="vbadge">${esc(m.vendor_label || "未知")}</span></label>`).join("")
    : `<span class="empty">没有从上游拿到模型；可在下方手动填写。</span>`;
}

function setAdhocModels(on) {
  document.querySelectorAll(".amodel").forEach(el => { el.checked = on; });
}

/* ---------- 运行 ---------- */
async function start() {
  const probes = [...document.querySelectorAll(".probe:checked")].map(x => x.value);
  if (!probes.length) return toast("至少勾选一个探针");
  const common = {
    probes,
    parallel: Number($("#parallel").value || 4),
    requests: $("#requests").value ? Number($("#requests").value) : null,
    concurrency: $("#concurrency").value ? Number($("#concurrency").value) : null,
  };
  let body;
  if (mode === "adhoc") {
    if (!adhoc || !adhoc.connection) return toast("先点击“获取模型列表”建立连接（失败也可以手动填模型）");
    let models = [...document.querySelectorAll(".amodel:checked")].map(x => x.value);
    const manual = $("#manualModels").value.split(/[\s,，]+/).map(x => x.trim()).filter(Boolean);
    models = [...new Set([...models, ...manual])];
    if (!models.length) return toast("至少选择一个模型或手动填写模型名");
    body = {
      ...common, connection_id: adhoc.connection.connection_id, models,
      vision: $("#adhocVision").checked, reasoning: $("#adhocReasoning").checked,
      context_tokens: Number($("#adhocContext").value || 0),
    };
  } else {
    if (!current) return toast("先选择配置文件");
    const channels = [...document.querySelectorAll(".ch:checked")].map(x => x.value);
    if (!channels.length) return toast("至少勾选一个渠道");
    const picked = [...document.querySelectorAll(".model:checked")].map(x => x.value);
    // 一个都没勾 = 跑这些渠道下的全部模型；有勾选则只跑勾选的
    body = {...common, config: current.name, channels, models: picked};
  }
  $("#startBtn").disabled = true;
  $("#startBtnTop").disabled = true;
  $("#startBtn").innerHTML = `<span class="spinner"></span> 启动中…`;
  $("#startBtnTop").innerHTML = `<span class="spinner"></span> 启动中…`;
  $("#runHint").textContent = "正在启动…";
  try {
    const {id} = await api("/api/runs", {
      method: "POST",
      headers: {"Content-Type": "application/json", "X-Qudao-Token": TOKEN},
      body: JSON.stringify(body),
    });
    activeId = id;
    $("#runPanel").hidden = false;
    await showRun(id);
  } catch (e) {
    activeId = null;
    updateStart();
    if (e.status === 409 && e.data && e.data.id) { activeId = e.data.id; await showRun(activeId); }
    toast(e.message);
  }
}

async function cancelRun() {
  if (!activeId) return;
  const btn = $("#cancelBtn");
  btn.disabled = true;
  btn.innerHTML = `<span class="spinner"></span> 取消中…`;
  try {
    await api("/api/runs/cancel", {
      method: "POST",
      headers: {"Content-Type": "application/json", "X-Qudao-Token": TOKEN},
      body: JSON.stringify({id: activeId}),
    });
    toast("已请求取消：不会再启动新的探针，已发出的请求会跑到结束");
  } catch (e) { toast(e.message); }
  finally { btn.disabled = false; btn.textContent = "取消"; }
}

let curRun = null;

function setSubTab(tab) {
  document.querySelectorAll(".stab").forEach(el => el.classList.toggle("active", el.dataset.stab === tab));
  $("#stabOverview").hidden = tab !== "overview";
  $("#stabReport").hidden = tab !== "report";
  $("#stabLog").hidden = tab !== "log";
  if (tab === "report") loadReportFrame();
}

function loadReportFrame() {
  if (!curRun) return;
  const url = curRun.report_url;
  const f = $("#reportFrame");
  const actions = document.querySelector("#stabReport .report-actions");
  if (!url) {
    // 必须清掉 iframe，否则会继续显示上一个运行的报告
    if (f.getAttribute("src")) f.removeAttribute("src");
    f.hidden = true;
    if (actions) actions.hidden = true;
    f.dataset.run = "";
    $("#reportHint").textContent = curRun.status === "running" ? "测试进行中，报告会在完成后自动显示" : "报告还没生成";
    return;
  }
  f.hidden = false;
  if (actions) actions.hidden = false;
  f.dataset.run = curRun.id;
  // 加时间戳避免 iframe 缓存旧版本
  f.src = url + (url.includes("?") ? "&" : "?") + "v=" + Date.now();
  $("#reportHint").textContent = "";
}

async function showRun(id) {
  clearTimeout(timer);
  // 只有点了"另一个"运行时才把子标签复位；同一运行轮询刷新时保持用户当前选中的标签
  if (curRun && curRun.id !== id) setSubTab("overview");
  activeId = id;
  if (location.hash !== "#" + id) history.replaceState(null, "", "#" + id);
  try {
    const run = await api("/api/runs/" + encodeURIComponent(id));
    renderRun(run);
    if (run.status === "running") {
      timer = setTimeout(() => showRun(id), 1000);
    } else {
      activeId = null;
      updateStart();
      // 停在"完整报告"标签时，运行一结束就把新报告装进来
      if (!$("#stabReport").hidden && $("#reportFrame").dataset.run !== run.id) loadReportFrame();
      await refreshHistory();
    }
  } catch (e) { toast(e.message); }
}

function badge(status) {
  const label = {running:"运行中", done:"完成", failed:"失败", interrupted:"中断", cancelled:"已取消"}[status] || status;
  return `<span class="badge ${esc(status)}">${esc(label)}</span>`;
}

function riskCell(risk) {
  if (!risk || risk.score == null) return `-`;
  const color = risk.score >= 55 ? "#dc2626" : risk.score >= 25 ? "#d97706" : "#059669";
  const pct = Math.max(2, Math.min(100, risk.score));
  return `<span class="riskbar" title="${esc(risk.label || "")}：${esc((risk.evidence || []).join("；"))}">
    <span class="t"><i style="width:${pct}%;background:${color}"></i></span>
    <b style="color:${color}">${esc(risk.level || "")}</b></span>`;
}

function renderRun(run) {
  $("#vtabRun").disabled = false;
  setView("run");
  $("#configSelect").disabled = run.status === "running";
  $("#fetchModels").disabled = run.status === "running";
  $("#runTitle").textContent = `运行 ${run.id}`;
  $("#runStatus").innerHTML = badge(run.status);
  const elapsed = run.elapsed_s == null ? "" : `${run.elapsed_s}s`;
  const source = run.adhoc
    ? `直连 ${esc(run.connection?.base_url || "")}`
    : `配置 ${esc(run.config || "-")}`;
  $("#runKv").innerHTML = [
    source,
    `开始 ${esc(run.started || "-")}`,
    elapsed ? `用时 ${esc(elapsed)}` : "",
    run.probes && run.probes.length ? `探针 ${esc(run.probes.join(", "))}` : "",
  ].filter(Boolean).map(x => `<span>${x}</span>`).join("");

  $("#runError").innerHTML = run.error ? `<div class="issue error">${esc(run.error)}</div>` : "";

  const running = run.status === "running";
  $("#cancelBtn").hidden = !running;
  const prog = run.progress;
  const pct = prog && prog.percent != null ? prog.percent : (running ? 0 : 100);
  $("#runProgress").hidden = !running && !prog;
  $("#progressFill").style.width = pct + "%";
  $("#progressText").textContent = running
    ? `${pct}%（${(prog && prog.done) || 0}/${(prog && prog.total) || "?"} 步）`
    : `${pct}% · ${(run.results || []).length} 个目标`;

  let psEntries = [];
  if (run.provider_summaries && Object.keys(run.provider_summaries).length) {
    psEntries = Object.entries(run.provider_summaries);
  } else if (run.provider_summary) {
    psEntries = [["", run.provider_summary]];
  }
  const multi = psEntries.length > 1;
  $("#runProvider").innerHTML = psEntries.map(([ch, ps]) => {
    const tags = (ps.platform_labels || []).map(x => `<span class="vbadge">${esc(x)}</span>`).join(" ");
    const vtags = (ps.vendor_labels || []).map(x => `<span class="vbadge" style="background:#f5f3ff;color:#5b21b6">${esc(x)}</span>`).join(" ");
    let html = `<div class="alert ${ps.mixed ? "warn" : "info"}">
      <b>${ps.mixed ? "混合资源" : "上游归属"}${multi && ch ? " · " + esc(ch) : ""}</b> ${tags}
      <div class="provider">厂商：${vtags || "-"}</div>
      <div class="provider">${esc(ps.detail || "")}</div>
    </div>`;
    if (ps.suspicious && ps.suspicious.length) {
      html += `<div class="alert bad">可疑：${ps.suspicious.map(esc).join("；")}</div>`;
    }
    return html;
  }).join("");

  const rows = (run.results || []).map(r => {
    const color = GRADE_COLOR[r.grade] || "#6b7280";
    const p = r.provider || {};
    const rise = p.official ? `<span class="pill ok">官方</span>`
      : p.reverse ? `<span class="pill warn" style="background:#fee2e2;color:#991b1b">疑似逆向</span>`
      : p.relay ? `<span class="pill warn">中转</span>` : "-";
    return `<tr>
      <td title="${esc((p.evidence || []).join("；"))}">${esc(r.channel)} / ${esc(r.model)}</td>
      <td>${esc(p.platform_label || "-")}</td>
      <td>${esc(p.vendor_label || "-")}</td>
      <td>${rise}</td>
      <td>${esc(r.protocol)}</td>
      <td><span class="grade" style="background:${color}">${esc(r.grade)}</span></td>
      <td class="num"><b>${r.total}</b></td>
      <td>${riskCell(r.risk)}</td>
      <td class="num" style="color:${r.fails ? "#dc2626" : "#6b7280"}">${r.fails}</td>
      <td class="num" style="color:${r.warns ? "#d97706" : "#6b7280"}">${r.warns}</td></tr>`;
  }).join("");
  $("#results").innerHTML = rows
    ? `<table><tr><th>渠道 / 模型</th><th>上游平台</th><th>模型厂商</th><th>归属</th><th>协议</th><th>等级</th><th>总分</th><th>掺水风险</th><th>失败</th><th>警告</th></tr>${rows}</table>`
    : (run.status === "running" ? `<div class="empty">测试进行中，结果会在完成后出现…</div>` : `<div class="empty">没有结果</div>`);

  curRun = run;
  $("#shareBtn").hidden = !run.report_url;
  $("#shareBtn").onclick = () => shareRun(run.id);
  $("#exportBtn").hidden = !run.report_url;
  $("#exportBtn").onclick = () => {
    // 直接触发下载：单文件 HTML，可离线打开或发给客户
    const a = document.createElement("a");
    a.href = "/export/" + encodeURIComponent(run.id) + ".html";
    a.download = "";
    document.body.appendChild(a); a.click(); a.remove();
    toast("已导出单文件报告，可直接发给客户");
  };
  $("#reportLine").innerHTML = run.report_url
    ? `<a href="/reports/${encodeURIComponent(run.id)}/requests.jsonl" target="_blank" rel="noopener">请求明细</a>`
    : "";
  if (!$("#stabReport").hidden) loadReportFrame();

  const log = $("#log");
  const atBottom = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
  log.textContent = (run.log && run.log.length) ? run.log.join("\n") : "（暂无日志）";
  if (atBottom) log.scrollTop = log.scrollHeight;

  document.querySelectorAll(".hitem").forEach(el => el.classList.toggle("active", el.dataset.id === run.id));
}

async function deleteRun(id) {
  if (!confirm(`删除运行 ${id}？报告与明细文件都会被删除，不可恢复。`)) return;
  try {
    await api("/api/runs/" + encodeURIComponent(id), {method: "DELETE", headers: {"X-Qudao-Token": TOKEN}});
    if (curRun && curRun.id === id) { curRun = null; activeId = null; $("#runPanel").hidden = true; setView("start"); }
    toast("已删除 " + id);
    await refreshHistory();
  } catch (e) { toast(e.message); }
}

async function shareRun(id) {
  try {
    const res = await api("/api/runs/share", {
      method: "POST",
      headers: {"Content-Type": "application/json", "X-Qudao-Token": TOKEN},
      body: JSON.stringify({id}),
    });
    // 服务端知道对外地址（内网 IP 或 --public-url）时用它，否则只能用当前地址（127.0.0.1 别人打不开）
    const url = res.url || (location.origin + res.path);
    if (!res.url && /^(localhost|127\.|\[::1\])/.test(location.hostname)) {
      toast("注意：服务只监听本机，这个链接别人打不开。用 --host 0.0.0.0 --allow-remote 启动");
    }
    try { await navigator.clipboard.writeText(url); toast("分享链接已复制到剪贴板"); }
    catch (_) { prompt("复制这个分享链接（只读，不含控制台令牌）：", url); }
  } catch (e) { toast(e.message); }
}

async function refreshHistory() {
  try {
    const {runs} = await api("/api/runs");
    $("#historyCount").textContent = runs.length ? `(${runs.length})` : "";
    const box = $("#history");
    if (!runs.length) { box.innerHTML = `<div class="empty">还没有运行记录</div>`; return; }
    box.innerHTML = runs.map(r => {
      const psums = r.provider_summaries && Object.keys(r.provider_summaries).length
        ? Object.values(r.provider_summaries) : (r.provider_summary ? [r.provider_summary] : []);
      const pv = psums.length
        ? (psums.some(x => x.mixed) ? "混合资源 · " : "") +
          [...new Set(psums.flatMap(x => x.platform_labels || []))].join(" / ")
        : "";
      const grades = (r.results || []).slice(0, 6).map(x =>
        `<span class="h-grade" style="background:${GRADE_COLOR[x.grade] || "#94a3b8"}" title="${esc(x.channel)}/${esc(x.model)}">${esc(x.grade)}</span>`).join("");
      const count = (r.results || []).length;
      const risky = (r.results || []).filter(x => x.risk && x.risk.level === "高").length;
      const hasReport = !!r.report_url;
      return `<div class="hitem ${r.id === activeId ? "active" : ""}" data-id="${esc(r.id)}" title="${esc(r.id)}">
        <div class="h-top"><span class="h-id">${esc(r.id)}</span>${badge(r.status)}</div>
        <div class="h-meta">${esc((r.started || "").replace("T", " ").slice(0, 19))}${pv ? " · " + esc(pv) : ""}${risky ? ` · <b style="color:#dc2626">高风险 ${risky}</b>` : ""}</div>
        <div class="h-grades">${grades}${count > 6 ? `<span class="h-meta">+${count - 6}</span>` : ""}</div>
        <div class="h-actions">
          <span class="hact" data-act="export" data-id="${esc(r.id)}" ${hasReport ? "" : 'style="display:none"'}>导出</span>
          <span class="hact" data-act="share" data-id="${esc(r.id)}" ${hasReport ? "" : 'style="display:none"'}>分享</span>
          <span class="hact danger" data-act="del" data-id="${esc(r.id)}">删除</span>
        </div>
      </div>`;
    }).join("");
    box.querySelectorAll(".hitem").forEach(el => el.addEventListener("click", (e) => {
      const act = e.target.closest(".hact");
      if (act) {
        e.stopPropagation();
        const a = act.dataset.act, id = act.dataset.id;
        if (a === "del") return deleteRun(id);
        if (a === "export") {
          const el = document.createElement("a");
          el.href = "/export/" + encodeURIComponent(id) + ".html";
          el.download = ""; document.body.appendChild(el); el.click(); el.remove();
          return toast("已导出单文件报告");
        }
        return shareRun(id);
      }
      showRun(el.dataset.id);
    }));
  } catch (e) { /* 历史刷新失败不打断主流程 */ }
}

document.querySelectorAll(".tab").forEach(el => el.addEventListener("click", () => setMode(el.dataset.mode)));
$("#probeCommon").addEventListener("click", () => setProbes("common"));
$("#probeAll").addEventListener("click", () => setProbes("all"));
$("#probeNone").addEventListener("click", () => setProbes("none"));
$("#modelAll").addEventListener("click", () => setAdhocModels(true));
$("#modelNone").addEventListener("click", () => setAdhocModels(false));
$("#modelAllCfg").addEventListener("click", () => setConfigModels(true));
$("#modelNoneCfg").addEventListener("click", () => setConfigModels(false));
$("#channelAll").addEventListener("click", () => setChannels(true));
$("#channelNone").addEventListener("click", () => setChannels(false));
$("#fetchModels").addEventListener("click", fetchModels);
$("#startBtn").addEventListener("click", start);
$("#startBtnTop").addEventListener("click", start);
$("#cancelBtn").addEventListener("click", cancelRun);
[
  "#adhocUrl", "#adhocKey", "#adhocProtocol", "#adhocApiVersion", "#adhocRegion",
  "#adhocAccessKey", "#adhocSecretKey", "#adhocHeaders", "#adhocProxy",
].forEach(sel => $(sel).addEventListener("input", invalidateAdhoc));
["#adhocProtocol"].forEach(sel => $(sel).addEventListener("change", invalidateAdhoc));
boot();

/* ---------- 配置编辑（新建 / 编辑 / 删除） ---------- */
let editorMode = "edit";

function openEditor(mode) {
  editorMode = mode;
  $("#editor").hidden = false;
  $("#editorTitle").textContent = mode === "create" ? "新建配置" : "编辑配置";
  $("#editorNameField").hidden = mode !== "create";
  $("#editorDelete").hidden = mode === "create";
  $("#editorMsg").innerHTML = "";
  $("#editorName").value = mode === "create" ? "" : (current?.name || "");
  if (mode === "create") {
    $("#editorText").value = "";
    $("#editorTemplate").hidden = false;
  } else {
    $("#editorTemplate").hidden = true;
    loadRaw(current?.name);
  }
  setTimeout(() => (mode === "create" ? $("#editorName") : $("#editorText")).focus(), 30);
}

async function loadRaw(name) {
  if (!name) return;
  try {
    const {text} = await api("/api/config/raw?name=" + encodeURIComponent(name));
    $("#editorText").value = text;
    validateEditor();
  } catch (e) { $("#editorMsg").innerHTML = `<div class="issue error">${esc(e.message)}</div>`; }
}

function closeEditor() { $("#editor").hidden = true; }

// 前端先做一次语法校验，避免每次保存都往返
function validateEditor() {
  const text = $("#editorText").value;
  if (!text.trim()) { $("#editorMsg").innerHTML = ""; return false; }
  let obj;
  try { obj = JSON.parse(text); }
  catch (e) {
    $("#editorMsg").innerHTML = `<div class="issue error"><b>JSON 语法错误</b>：${esc(e.message)}</div>`;
    return false;
  }
  if (!obj || typeof obj !== "object" || Array.isArray(obj)) {
    $("#editorMsg").innerHTML = `<div class="issue error">配置必须是 JSON 对象</div>`;
    return false;
  }
  const n = Array.isArray(obj.channels) ? obj.channels.length : 0;
  $("#editorMsg").innerHTML = n
    ? `<div class="issue warning" style="background:#eff6ff;color:#1e3a8a;border-color:#bfdbfe">JSON 合法 · ${n} 个渠道（保存时服务端会再次校验结构）</div>`
    : `<div class="issue error">配置里没有 channels</div>`;
  return n > 0;
}

async function saveEditor() {
  const text = $("#editorText").value;
  if (!validateEditor()) return toast("JSON 有问题，先修一下");
  const btn = $("#editorSave");
  btn.disabled = true;
  try {
    if (editorMode === "create") {
      const name = $("#editorName").value.trim();
      if (!name) { btn.disabled = false; return toast("请填写文件名，例如 my-relay.json"); }
      await api("/api/config/create", {
        method: "POST",
        headers: {"Content-Type": "application/json", "X-Qudao-Token": TOKEN},
        body: JSON.stringify({name: name.endsWith(".json") ? name : name + ".json", text}),
      });
    } else {
      await api("/api/config/save", {
        method: "POST",
        headers: {"Content-Type": "application/json", "X-Qudao-Token": TOKEN},
        body: JSON.stringify({name: current.name, text}),
      });
    }
    closeEditor();
    toast("已保存");
    await boot();
  } catch (e) {
    const issues = (e.data && e.data.issues) || [];
    $("#editorMsg").innerHTML = `<div class="issue error"><b>${esc(e.message)}</b></div>` +
      issues.map(i => `<div class="issue error">${esc(i.message)}</div>`).join("");
  } finally { btn.disabled = false; }
}

async function deleteEditor() {
  if (editorMode === "create" || !current) return;
  if (!confirm(`确定删除配置 ${current.name}？该操作不可撤销。`)) return;
  try {
    await api("/api/config/" + encodeURIComponent(current.name), {
      method: "DELETE",
      headers: {"X-Qudao-Token": TOKEN},
    });
    closeEditor();
    toast("已删除");
    await boot();
  } catch (e) { $("#editorMsg").innerHTML = `<div class="issue error">${esc(e.message)}</div>`; }
}

async function fillTemplate() {
  try {
    const {text} = await api("/api/config/template");
    $("#editorText").value = text;
    validateEditor();
  } catch (e) { toast(e.message); }
}

document.querySelectorAll(".stab").forEach(el => el.addEventListener("click", () => setSubTab(el.dataset.stab)));
$("#reportReload").addEventListener("click", loadReportFrame);
$("#reportNewTab").addEventListener("click", () => {
  if (curRun && curRun.report_url) window.open(curRun.report_url, "_blank", "noopener");
});
document.querySelectorAll(".vtab").forEach(el => el.addEventListener("click", () => {
  if (!el.disabled) setView(el.dataset.view);
}));
$("#cfgNew").addEventListener("click", () => openEditor("create"));
$("#cfgEdit").addEventListener("click", () => current && openEditor("edit"));
$("#editorClose").addEventListener("click", closeEditor);
$("#editorSave").addEventListener("click", saveEditor);
$("#editorDelete").addEventListener("click", deleteEditor);
$("#editorTemplate").addEventListener("click", fillTemplate);
$("#editorText").addEventListener("input", validateEditor);
$("#editor").addEventListener("click", e => { if (e.target.id === "editor") closeEditor(); });
