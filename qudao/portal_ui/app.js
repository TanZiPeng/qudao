const app = document.querySelector('#app')
const modal = document.querySelector('dialog')
const notice = document.querySelector('#notice')
const labels = {queued:'排队中',running:'检测中',failed:'未达标',pending:'待审核',approved:'已通过',rejected:'已驳回'}
const protocolName = protocol=>state.protocols[protocol].split(' (')[0]
const policyFor = (item,protocol)=>state.non_chat.includes(protocol)?
  {...item.policy,require_stream:false,require_tools:false,require_limit:false,require_profile:false,
   require_multiturn:false,require_signature:false,require_params:false,require_cutoff:false,require_identity:false,
   require_cache:false}:item.policy
const paths = {
  overview:'M3 5h18v5H3zM3 14h18v5H3zM6 7.5h1m-1 9h1',
  history:'M3 11a9 9 0 1 1 2 7M3 5v6h6m3-4v6l3 2',
  standards:'M3 6h6m4 0h8M3 18h12m4 0h2M3 12h2m4 0h12M9 4h4v4H9zM5 10h4v4H5zM15 16h4v4h-4z',
  users:'M15 20v-2a5 5 0 0 0-5-5H7a5 5 0 0 0-5 5v2M12 7a3.5 3.5 0 1 1-7 0 3.5 3.5 0 0 1 7 0M16 4a3.5 3.5 0 0 1 0 7m1 3q5 0 5 6',
  review:'M9 4H5v17h14V4h-4m-6-2h6v4H9zm-1 11 3 3 5-6',
  plus:'M5 12h14M12 5v14', play:'M6 4l13 8-13 8z',
  down:'M6 9l6 6 6-6', close:'M6 6l12 12M18 6 6 18',
  help:'M22 12a10 10 0 1 1-20 0 10 10 0 0 1 20 0M9 9a3 3 0 1 1 4 3q-1 .5-1 2m0 3h.01',
  box:'M3 14l4-9h10l4 9v6H3zm0 0h5l1 2h6l1-2h5'
}
const icon = name=>`<svg aria-hidden="true" viewBox="0 0 24 24"><path d="${paths[name]}"/></svg>`
const mark = `<div class="brand"><svg viewBox="0 0 32 32"><path d="M4 11 16 4l12 7-12 7zM4 16l12 7 12-7M4 21l12 7 12-7"/></svg>渠道测试平台</div>`
const escapeHTML = value => String(value ?? '').replace(/[&<>"']/g, char => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[char]))
const button = (action, title, id='', style='') => `<button type="button" data-action="${action}" data-id="${id}" class="${style}">${title}</button>`
const busy = run=>['queued','running'].includes(run?.status)
const badge = status => `<span class="badge ${status==='approved'?'good':['failed','rejected'].includes(status)?'bad':status?'blue':''}">${labels[status]||'未测试'}</span>`
const date = iso => new Date(iso).toLocaleString('zh-CN',{hour12:false})
const policyFields=[
  ['samples','基础采样次数',3,10],['min_success','最低成功率 (%)',50,100],
  ['max_p95_ms','基础耗时 P95 上限 (秒)',.5,60],['stream_samples','流式采样次数',3,20],
  ['max_ttft_p10_ms','TTFT P10 上限 (秒)',0,60],['max_ttft_avg_ms','平均首 token 上限 (秒)',0,60],
  ['max_ttft_p95_ms','TTFT P95 上限 (秒)',0,60],['min_tps','输出速度 P10 下限 (tok/s)',0,10000],
  ['min_cache_hit','缓存命中率下限 (%)',0,100],['cache_samples','缓存采样次数 (2–20)',2,20]
]
const flags={require_stream:'流式测速',require_incremental:'真假流式（持续增量）',require_multiturn:'多轮对话',require_tools:'工具参数',require_limit:'输出上限透传',require_profile:'模型专用探针',require_signature:'Claude 签名标签',require_params:'参数透传 / 不支持参数',require_cutoff:'知识截止',require_identity:'身份询问',require_cache:'提示缓存命中率'}
const scale=key=>key.endsWith('_ms')?1000:1
const duration=value=>value==null?'—':`${(value/1000).toFixed(3)} s`
const rate=value=>value==null?'—':`${value} tok/s`
const requestCount=policy=>policy.samples+(policy.require_stream?policy.stream_samples:0)+Number(policy.require_tools)+Number(!!policy.require_limit)+Number(!!policy.require_profile)+Number(!!policy.require_multiturn)*3+Number(!!policy.require_signature)+Number(!!policy.require_params)+Number(!!policy.require_cutoff)*2+Number(!!policy.require_identity)+(policy.require_cache?policy.cache_samples:0)
function policyText(policy) {
  const parts=[`基础 ${policy.samples} 次`,`成功率 ≥ ${policy.min_success}%`,`全程 P95 ≤ ${policy.max_p95_ms/1000}s`]
  if (policy.require_stream) {
    parts.push(policy.stream_samples?`流式 ${policy.stream_samples} 次`:'流式')
    for (const [key,label] of [['max_ttft_p10_ms','TTFT P10'],['max_ttft_avg_ms','平均首 token'],['max_ttft_p95_ms','TTFT P95']]) {
      if (policy[key]) parts.push(`${label} ≤ ${policy[key]/1000}s`)
    }
    if (policy.min_tps) parts.push(`速度 P10 ≥ ${policy.min_tps} tok/s`)
    if (policy.require_incremental) parts.push('真假流式')
  }
  if (policy.require_multiturn) parts.push('多轮对话')
  if (policy.require_tools) parts.push('工具参数')
  if (policy.require_limit) parts.push('输出上限')
  if (policy.require_profile) parts.push('模型专用探针')
  if (policy.require_signature) parts.push('Claude 签名标签')
  if (policy.require_params) parts.push('参数校验')
  if (policy.require_cutoff) parts.push('知识截止')
  if (policy.require_identity) parts.push('身份询问')
  if (policy.require_cache) parts.push(`提示缓存 ≥ ${policy.min_cache_hit}%（${policy.cache_samples} 次）`)
  return parts.join(' · ')
}
let state, admin, page='overview', filter='', timer, epoch=0, search='', family=''
const starting = new Set()

function toast(message) {
  ;(modal.open ? modal : document.body).append(notice)
  notice.textContent = message
  notice.hidden = false
  clearTimeout(timer)
  timer = setTimeout(() => notice.hidden=true, 4000)
}

async function api(path, data) {
  const response = await fetch('/api/'+path, data ? {
    method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)
  } : {})
  const result = await response.json()
  if (response.status === 401 && path !== 'login') {
    login()
    throw Error('请登录')
  }
  if (!response.ok) {
    const error = Error(result.error || '请求失败')
    error.needKey = !!result.need_key
    throw error
  }
  return result
}

function login() {
  epoch++
  state = null
  modal.close()
  page='overview'
  filter=''
  search=family=''
  app.innerHTML = `<header>${mark}</header><div class="login">
    <form class="loginbox" id="login"><div class="login-icon">${icon('box')}</div><h1>登录</h1>
    <p class="muted login-sub">使用管理员分配的平台账号登录渠道测试平台</p>
    <label>用户名<input required name="username" autocomplete="username" placeholder="输入用户名"></label>
    <label>密码<input required type="password" name="password" autocomplete="current-password" placeholder="输入密码"></label>
    <button class="primary">登录</button></form></div>`
}

async function refresh() {
  const current = ++epoch
  const next = await api('state')
  if (current !== epoch) return
  if (JSON.stringify(state) === JSON.stringify(next)) return
  const arrived = state && next.runs.some(run=>run.status==='pending' && !state.runs.some(previous=>previous.id===run.id && previous.status==='pending'))
  state = next
  admin = state.user.role==='admin'
  render()
  if (arrived && admin && !modal.open) toast('有新报告达标，请前往审核中心')
}

function familyPicker() {
  return `<div class="segments">${['','GPT','Claude','Gemini'].map(value=>button('family',value||'全部',value,family===value?'active':'')).join('')}</div>`
}

function records() {
  return state.runs.filter(run=>{
    if (page==='review' && run.status!=='pending') return false
    if (filter && run.status!==filter && !(filter==='running' && run.status==='queued')) return false
    return [...run.models,run.channel_name,run.username,run.host,state.catalog[run.kind].name].join(' ').toLowerCase().includes(search.trim().toLowerCase())
  })
}

function ledger(title, subtitle='') {
  return `<section class="panel"><div class="panel-head"><div>
    <div class="eyebrow">${page==='review'?'REVIEW':'RECORDS'}</div><h1>${title}</h1>
    ${subtitle?`<p class="page-sub">${subtitle}</p>`:''}</div><div class="actions">
    <input id="search" type="search" aria-label="搜索记录" placeholder="搜索模型、渠道或账号" value="${escapeHTML(search)}">
    ${page==='review'?'':`<select id="filter" aria-label="筛选状态"><option value="">全部状态</option>${Object.entries(labels).map(([key,title])=>`<option value="${key}" ${key===filter?'selected':''}>${title}</option>`).join('')}</select>`}</div></div>
    <div id="records">${table(records())}</div></section>`
}

const runFor = entry=>state.runs.find(run=>run.id===entry.run_id)
const typeTag = kind=>`<span class="tag ${state.catalog[kind].family}">${escapeHTML(state.catalog[kind].name)}</span>`
const modelTags = models=>models.map(model=>`<code>${escapeHTML(model)}</code>`).join(' ')

function channelRows() {
  const entries=state.channels.filter(entry=>(!family || state.catalog[entry.kind].family===family) &&
    [entry.name, state.catalog[entry.kind].name, ...entry.models].join(' ').toLowerCase().includes(search.trim().toLowerCase()))
  const rows=entries.map(entry=>{
    const run=runFor(entry)
    const running=busy(run) || starting.has(entry.id)
    const progress=run?.result?.models || []
    const current=busy(run)?entry.models[progress.length]:''
    return `<tr><td><b>${escapeHTML(entry.name)}</b><div class="muted">${escapeHTML(entry.url.split('/')[2])}</div></td>
      <td>${typeTag(entry.kind)}<div class="muted">${protocolName(entry.protocol)} · ${entry.gateway?'兼容网关':'直连'}</div></td>
      <td class="models">${modelTags(entry.models)}${entry.mapping && Object.keys(entry.mapping).length?`<div class="muted">已映射 ${Object.keys(entry.mapping).length} 个模型</div>`:''}</td>
      <td>${badge(running?'running':run?.status)}${run?`<div class="muted">${running?(run.progress||(starting.has(entry.id)?'提交中…':`已测 ${progress.length}/${entry.models.length}${current?` · 等待 ${current}`:''}`)):`达标 ${progress.filter(item=>item.passed).length}/${entry.models.length}`}</div>`:''}${!run&&starting.has(entry.id)?'<div class="progress"><i></i></div>':''}
      ${busy(run)?'<div class="progress"><i></i></div>':''}${run?.result?.warnings?`<small>需复核 ${run.result.warnings} 项</small>`:''}</td>
      <td class="ops">${run?button('detail',running?'进度':'结果',run.id,'link'):''}
      ${running?'':button('start',run?'重测':'测试',entry.id,'link')+button('edit','编辑',entry.id,'link')+button('copy-channel','复制',entry.id,'link')+button('remove','移除',entry.id,'link danger')}</td></tr>`
  }).join('')
  return `<div class="scroll"><table><thead><tr><th>渠道账号</th><th>类型 / 协议</th><th>测试模型</th><th>状态</th><th>操作</th></tr></thead><tbody>${rows}</tbody></table></div>
    ${!entries.length?empty(state.channels.length?'没有符合条件的渠道':(state.runs.length?'当前没有保存的渠道配置。历史记录可在「测试记录」查看，或点击记录中的「重测」重新输入密钥。':'请先添加渠道账号，可连续添加多个账号后分别测试。')):''}`
}

function overviewStats() {
  const runs=state.runs
  const running=runs.filter(item=>busy(item)).length
  const pending=runs.filter(item=>item.status==='pending').length
  const approved=runs.filter(item=>item.status==='approved').length
  return `<div class="stats-grid">
    <div class="stat-card"><small>渠道配置</small><strong>${state.channels.length}</strong><span>当前登录会话</span></div>
    <div class="stat-card blue"><small>检测中</small><strong>${running}</strong><span>排队与执行中</span></div>
    <div class="stat-card amber"><small>待审核</small><strong>${pending}</strong><span>${admin?'等待管理员处理':'等待审核'}</span></div>
    <div class="stat-card green"><small>已通过</small><strong>${approved}</strong><span>累计通过记录</span></div>
  </div>`
}

function channels() {
  const count=state.channels.filter(entry=>!entry.run_id && !starting.has(entry.id)).length
  return `<section class="panel"><div class="panel-head"><div>
    <div class="eyebrow">INSPECTION</div><h1>渠道测试 <span class="count">${state.channels.length}</span></h1>
    <p class="page-sub">添加渠道账号，按验收标准执行检测，全部模型达标后自动进入审核。</p></div>
    <div class="actions">${count>1?button('all',icon('play')+'测试全部未测渠道') : ''}
    ${button('add',icon('plus')+'添加渠道账号','','primary')}</div></div>
    ${overviewStats()}
    <div class="tip">${icon('help')}<span>渠道配置按账号永久保存，登录与重启后均可见，直到手动删除或账号停用；历史测试记录单独保留。</span></div>
    <div class="row toolbar">${familyPicker()}<input type="search" id="search" placeholder="搜索渠道或模型" aria-label="搜索渠道或模型" value="${escapeHTML(search)}"></div>
    <div id="records">${channelRows()}</div></section>`
}

function render() {
  const pending = state.runs.filter(run => run.status==='pending')
  const pages = {overview:'渠道测试', history:'测试记录', standards:'测试标准', ...(admin ? {review:'待审核',users:'用户管理'} : {})}
  const nav = Object.entries(pages).map(([key,title])=>button('page',icon(key)+title+(key==='review' && pending.length?` <em>${pending.length}</em>`:''),key,key===page?'active':'')).join('')
  let content
  if (page==='standards') {
    content = `<section class="panel"><div class="panel-head"><div><div class="eyebrow">STANDARDS</div><h1>测试标准</h1>
      <p class="page-sub">按渠道类型维护验收门槛与探针开关，变更仅影响之后创建的新任务。</p></div><div class="actions">${familyPicker()}</div></div>
      <div class="tip">所有渠道均可选择全部 ${Object.keys(state.protocols).length} 种协议。向量、图片生成和重排不检测流式与工具调用。</div>
      <div class="scroll"><table><thead><tr><th>渠道类型</th><th>默认协议</th><th>验收要求（每个模型）</th><th>操作</th></tr></thead><tbody>
      ${Object.entries(state.catalog).filter(([,item])=>!family || item.family===family).map(([kind,item])=>`
      <tr><td>${typeTag(kind)}</td><td>${protocolName(item.native[0])}</td><td>
        <div class="policy-text">${policyText(item.policy)}</div>
        <details class="probe-details"><summary>适用探针 · ${item.probes.length} 项</summary>
          <div class="probe-tags">${item.probes.map(probe=>`<span>${escapeHTML(probe)}</span>`).join('')}</div></details>
      </td>
      <td class="ops">${button('policy',admin?'调整标准':'查看特征',kind,'link')}${button('add','添加渠道',kind,'link')}</td></tr>`).join('')}</tbody></table></div></section>`
  } else if (page==='users') {
    content = `<section class="panel"><div class="panel-head"><div><div class="eyebrow">USERS</div><h1>用户管理 <span class="count">${state.users.length}</span></h1>
      <p class="page-sub">创建供应商登录账号，停用后立即退出登录并撤销公开分享链接。</p></div>${button('user',icon('plus')+'创建登录账号','','primary')}</div>
      ${state.users.map(user=>`<div class="account row"><b>${escapeHTML(user.username)}</b><span class="muted">${user.active?'正常':'已停用'}</span>
      ${button('access',user.active?'停用':'启用',user.id,user.active?'danger':'')}</div>`).join('') || empty('创建账号后，将登录信息安全地交给客户。')}</section>`
  } else if (page==='review') {
    content = ledger(`待审核 · ${pending.length}`, '全部模型达标的报告会集中出现在这里，等待管理员审核。')
  } else {
    content = page==='overview'?channels():ledger('测试记录', '查看历史检测结果、需复核提示，并进入详情页查看原始请求与响应。')
  }
  const focused = document.activeElement.id==='search'
  app.innerHTML = `<header>${mark}<nav>${nav}</nav>${button('profile',`<i>${escapeHTML(state.user.username[0])}</i><span>${escapeHTML(state.user.username)}</span>${icon('down')}`,'','profile')}</header>
    <main>${content}</main>`
  if (focused) document.querySelector('#search')?.focus()
}

function empty(copy) {
  return `<div class="empty">${icon('box')}<p class="muted">${copy}</p></div>`
}

function table(rows) {
  if (!rows.length) return search || filter ? empty('没有匹配结果，请更换关键词或筛选条件。') : empty(page==='review'?'全部模型达标的渠道会自动出现在这里。':'暂无测试记录。')
  return `<div class="scroll"><table><thead><tr><th>渠道账号 / 类型</th><th>模型</th>${admin?'<th>提交人</th>':''}<th>基础 / 流式成功率</th><th>最慢平均首 token</th><th>最低速度 P10</th><th>状态</th><th>提交时间</th><th>操作</th></tr></thead><tbody>
    ${rows.map(run=>`<tr><td>${escapeHTML(run.channel_name || run.host)}<div class="muted">${escapeHTML(state.catalog[run.kind].name)}</div></td><td class="models">${modelTags(run.models)}</td>
      ${admin?`<td>${escapeHTML(run.username)}</td>`:''}<td>${run.result?run.result.success+'%':'—'} / ${run.result?.metrics?run.result.metrics.stream_success+'%':'—'}</td>
      <td>${duration(run.result?.metrics?.ttft_avg_ms)}</td><td>${rate(run.result?.metrics?.tps_p10)}</td>
      <td>${badge(run.status)}${run.result?.warnings?`<small>复核 ${run.result.warnings} 项</small>`:''}${busy(run)?`<small>${escapeHTML(progressText(run))}</small>`:''}</td><td>${date(run.created)}</td><td class="ops">${button('detail',admin && run.status==='pending'?'审核':'详情',run.id,'link')}${busy(run)?'':button('reuse','重测',run.id,'link')+button('delete','删除',run.id,'link danger')}</td></tr>`).join('')}</tbody></table></div>`
}

function openPanel(title, html) {
  modal.className=''
  notice.hidden = true
  document.body.append(notice)
  modal.innerHTML = `<div class="modal-head row"><h2>${escapeHTML(title)}</h2>${button('close','关闭')}</div><div class="modal-body">${html}</div>`
  if (!modal.open) modal.showModal()
  modal.querySelector('.modal-body').scrollTop=0
}

const parseModels = value=>[...new Set(value.split(/[\s,，;；]+/).filter(Boolean))]
const progressText = run=>run.progress || `已测 ${run.result?.models?.length || 0}/${run.models.length}`

const modelNamePattern = /^[a-zA-Z0-9][a-zA-Z0-9._:-]{0,199}$/

function channelForm(entry,kind,template=null) {
  const draft=entry || template || {kind}
  const selectedKind=kind || draft.kind
  const groups=['GPT','Claude','Gemini'].map(group=>`<optgroup label="${group}">${
    Object.entries(state.catalog).filter(([,item])=>item.family===group).map(([value,item])=>
      `<option value="${value}" ${value===selectedKind?'selected':''}>${escapeHTML(item.name)}</option>`).join('')
  }</optgroup>`).join('')
  const title=entry?'编辑渠道账号':'添加渠道账号'
  openPanel(title,`<form id="channel" autocomplete="off">
    ${entry?`<input type="hidden" name="id" value="${entry.id}">`:''}
    <label>渠道账号名称<input name="name" required maxlength="60" value="${escapeHTML(draft.name)}" placeholder="例如：香港节点 01"></label>
    <label>渠道类型<select name="kind">${groups}</select></label>
    <label>接入协议<select name="protocol">${Object.entries(state.protocols).map(([value,title])=>`<option value="${value}">${escapeHTML(title)}</option>`).join('')}</select></label>
    <div id="guidance" class="muted"></div>
    <label>接口地址<input type="url" name="url" required maxlength="1024"></label>
    <label>API Key / 访问令牌
      <span class="key-row">
        <input name="key" type="password" autocomplete="new-password" ${entry?'':'required'}
          placeholder="${entry?'留空沿用已保存的密钥':'仅限已授权接口，不要填写账号密码或 Cookie'}">
        ${entry?'<button type="button" id="toggle-key" class="mini-btn">查看密钥</button>':''}
      </span>
    </label>
    <div class="row model-head-row"><label for="model-entry">测试模型 / 部署名 <span class="required">*</span></label>
      <button type="button" id="load-models" title="按所选协议查询上游模型列表">获取模型</button></div>
    <div class="model-box" id="model-box">
      <span id="model-tags" class="model-tags"></span>
      <input id="model-entry" class="model-entry" autocomplete="off"
        placeholder="输入模型名后回车添加，支持逗号或换行批量粘贴">
    </div>
    <input type="hidden" name="models" id="models-value">
    <input type="hidden" name="mapping_json" id="mapping-json" value="{}">
    <div class="model-line"><span id="preview" class="muted"></span><button type="button" id="edit-mapping" class="link-btn">编辑映射</button></div>
    <div id="mapping-editor" class="mapping-editor" hidden></div>
    <div class="quick-actions">
      <button type="button" id="fill-related" title="将上游发现的相关模型全部填入；尚未获取时会自动获取">填入相关模型</button>
      <button type="button" id="copy-models">全部复制</button>
      <button type="button" id="clear-models">清空全部</button>
    </div>
    <div id="model-status" class="muted" role="status"></div>
    <div id="model-picker" hidden><div class="row picker-bar"><input type="search" placeholder="搜索可用模型" aria-label="搜索可用模型">
      <button type="button" id="fill-matches">填入全部匹配</button></div><div class="choices"></div></div>
    <div class="hint" id="limits"></div>
    <p class="muted">获取模型仅查询模型列表接口，不保证每个模型可调用。测试可能产生费用，全部模型达标后自动送审。</p>
    <div class="actions">${entry?'<button class="primary">保存</button>':'<button class="primary">添加</button><button value="more">添加并继续</button>'}${button('close','取消')}</div></form>`)
  modal.className='drawer'
  const form=modal.querySelector('form')
  const fields=form.elements
  let selected=[...new Set(draft.models || [])]
  const mapping={...(draft.mapping || {})}
  let available=[], revision=0, mapOpen=false
  const load=form.querySelector('#load-models')
  const panel=form.querySelector('#model-picker')
  const search=panel.querySelector('input')
  const choices=panel.querySelector('.choices')
  const fillMatches=form.querySelector('#fill-matches')
  const status=form.querySelector('#model-status')
  const tags=form.querySelector('#model-tags')
  const modelBox=form.querySelector('#model-box')
  const entryInput=form.querySelector('#model-entry')
  const hiddenModels=form.querySelector('#models-value')
  const hiddenMapping=form.querySelector('#mapping-json')
  const previewBox=form.querySelector('#preview')
  const mappingBox=form.querySelector('#mapping-editor')
  const mapButton=form.querySelector('#edit-mapping')

  const cleanMapping=()=>Object.fromEntries(Object.entries(mapping)
    .map(([key,value])=>[key,(value || '').trim()])
    .filter(([key,value])=>selected.includes(key) && value && value !== key))
  function renderTags() {
    hiddenModels.value=selected.join('\n')
    hiddenMapping.value=JSON.stringify(cleanMapping())
    tags.innerHTML=selected.map(name=>{
      const target=(mapping[name] || '').trim()
      const mapped=target && target!==name
      return `<span class="model-chip" title="${escapeHTML(mapped?`${name} ⇄ ${target}`:name)}">
        <span class="chip-name">${escapeHTML(name)}</span>${mapped?`<button type="button" class="chip-map" data-edit-map="${escapeHTML(name)}" title="已映射到 ${escapeHTML(target)}，点击编辑映射">⇄</button>`:''}
        <button type="button" class="chip-remove" data-remove-model="${escapeHTML(name)}" aria-label="移除 ${escapeHTML(name)}">×</button></span>`
    }).join('')
    const mappedCount=Object.keys(cleanMapping()).length
    previewBox.textContent=`已选 ${selected.length} 个模型${mappedCount?` · 已映射 ${mappedCount} 个`:''}`
    mapButton.hidden=!selected.length
    mapButton.textContent=mapOpen?'收起映射':'编辑映射'
    if (!panel.hidden) renderChoices()
  }
  function renderMapping() {
    if (!mapOpen || !selected.length) { mappingBox.hidden=true; mappingBox.innerHTML=''; return }
    mappingBox.hidden=false
    mappingBox.innerHTML=`<div class="mapping-title">模型映射 <small>指定实际发往上游的模型 / 部署 ID；留空表示同名</small></div>
      <div class="mapping-list">${selected.map(name=>`<label class="mapping-row"><code>${escapeHTML(name)}</code>
        <input data-map-input="${escapeHTML(name)}" value="${escapeHTML(mapping[name] || '')}" placeholder="上游模型 ID / 部署名（留空同名）" maxlength="200" autocomplete="off"></label>`).join('')}</div>`
  }
  function addModel(raw) {
    const name=(raw || '').trim()
    if (!name) return false
    if (!modelNamePattern.test(name)) {
      status.textContent=`模型名 ${name.slice(0,40)} 格式不正确：仅允许字母、数字和 . _ : -`
      return false
    }
    if (selected.includes(name)) return false
    selected.push(name)
    return true
  }
  function removeModel(name) {
    selected=selected.filter(item=>item!==name)
    delete mapping[name]
  }
  function addMany(names) {
    let added=0
    for (const name of names) if (addModel(name)) added++
    if (added) { renderTags(); renderMapping() }
    return added
  }
  function commitEntry() {
    if (!entryInput.value.trim()) return
    const tokens=parseModels(entryInput.value)
    let added=false
    for (const token of tokens) added=addModel(token) || added
    entryInput.value=''
    if (added) { status.textContent=''; renderTags(); renderMapping() }
  }
  form._commitEntry=commitEntry
  function resetPicker() {
    revision++
    available=[]
    panel.hidden=true
    choices.replaceChildren()
    search.value=''
    status.textContent=''
  }
  function renderChoices() {
    if (panel.hidden) return
    const chosen=new Set(selected)
    const query=search.value.trim().toLowerCase()
    const matches=available.filter(model=>model.toLowerCase().includes(query))
    const shown=matches.slice(0,200)
    choices.innerHTML=shown.map(model=>`<label><input type="checkbox" value="${escapeHTML(model)}"
      ${chosen.has(model)?'checked':''}>${escapeHTML(model)}</label>`).join('') || '没有匹配的模型'
    const additions=matches.filter(model=>!chosen.has(model))
    fillMatches.disabled=!additions.length
    fillMatches.textContent=`填入全部匹配 (${additions.length})`
    if (status.dataset.kind!=='error') {
      status.textContent=`上游列出 ${available.length} 个 · 匹配 ${matches.length} 个${matches.length>200?'，仅展示前 200 个，请搜索缩小范围':''}${panel.dataset.skipped && panel.dataset.skipped!=='0'?` · 已跳过 ${panel.dataset.skipped} 个不支持的标识`:''}`
    }
  }
  tags.addEventListener('click',event=>{
    const remove=event.target.closest('[data-remove-model]')
    if (remove) { removeModel(remove.dataset.removeModel); renderTags(); renderMapping(); return }
    const mapToggle=event.target.closest('[data-edit-map]')
    if (mapToggle) {
      mapOpen=true
      renderMapping(); renderTags()
      const input=[...mappingBox.querySelectorAll('[data-map-input]')].find(item=>item.dataset.mapInput===mapToggle.dataset.editMap)
      input?.focus(); input?.scrollIntoView({block:'nearest'})
    }
  })
  modelBox.addEventListener('click',event=>{
    if (event.target===modelBox) entryInput.focus()
  })
  entryInput.addEventListener('keydown',event=>{
    if (event.key==='Enter' || event.key===',' || event.key==='，' || event.key===';' || event.key==='；') {
      event.preventDefault(); commitEntry(); return
    }
    if (event.key==='Backspace' && !entryInput.value && selected.length) {
      removeModel(selected[selected.length-1]); renderTags(); renderMapping()
    }
  })
  entryInput.addEventListener('input',()=>{
    if (/[\s,，;；]/.test(entryInput.value)) commitEntry()
  })
  entryInput.addEventListener('blur',commitEntry)
  mappingBox.addEventListener('input',event=>{
    const input=event.target.closest('[data-map-input]')
    if (!input) return
    const value=input.value.trim()
    if (value && value!==input.dataset.mapInput) mapping[input.dataset.mapInput]=value
    else delete mapping[input.dataset.mapInput]
    renderTags()
  })
  mapButton.onclick=()=>{ mapOpen=!mapOpen; renderMapping(); mapButton.textContent=mapOpen?'收起映射':'编辑映射' }
  choices.onchange=event=>{
    if (!event.target.matches('input[type=checkbox]')) return
    if (event.target.checked) addModel(event.target.value)
    else removeModel(event.target.value)
    renderTags(); renderMapping()
  }
  search.oninput=renderChoices
  search.onkeydown=event=>{if (event.key==='Enter') event.preventDefault()}
  fillMatches.onclick=()=>{
    const chosen=new Set(selected)
    const query=search.value.trim().toLowerCase()
    addMany(available.filter(model=>!chosen.has(model) && model.toLowerCase().includes(query)))
  }
  fields.url.oninput=fields.key.oninput=()=>{ delete status.dataset.kind; resetPicker() }
  async function loadModels(fillAll=false) {
    if (!fields.url.reportValidity() || !fields.key.reportValidity()) return false
    resetPicker()
    const current=revision
    delete status.dataset.kind
    load.disabled=true
    load.textContent='加载中…'
    try {
      const data=await api('models',{id:entry?.id,kind:fields.kind.value,protocol:fields.protocol.value,
        url:fields.url.value,key:fields.key.value})
      if (revision!==current || !form.isConnected) return false
      available=data.models || []
      if (!available.length) {
        status.dataset.kind='error'
        status.textContent='上游没有返回可填写的模型，请检查权限或手动填写。'
        return false
      }
      panel.dataset.skipped=data.skipped ?? 0
      panel.hidden=false
      if (fillAll) addMany(available)
      else if (!selected.length) addMany(available)
      renderChoices()
      return true
    } catch(error) {
      if (revision===current) { status.dataset.kind='error'; status.textContent=error.message }
      return false
    } finally {
      if (revision===current) { load.disabled=false; load.textContent='获取模型' }
    }
  }
  load.onclick=()=>loadModels(false)
  form.querySelector('#fill-related').onclick=async ()=>{
    if (available.length) {
      const added=addMany(available)
      delete status.dataset.kind
      renderChoices()
      if (added) status.textContent=`已填入 ${added} 个相关模型，上游共 ${available.length} 个`
    } else {
      delete status.dataset.kind
      await loadModels(true)
    }
  }
  form.querySelector('#copy-models').onclick=async ()=>{
    if (!selected.length) { toast('当前没有模型'); return }
    try { await navigator.clipboard.writeText(selected.join('\n')); toast(`已复制 ${selected.length} 个模型`) }
    catch { toast('复制失败，请手动选择模型标签') }
  }
  form.querySelector('#clear-models').onclick=()=>{
    if (!selected.length) return
    selected=[]
    for (const key of Object.keys(mapping)) delete mapping[key]
    delete status.dataset.kind
    status.textContent='已清空模型列表'
    renderTags(); renderMapping()
    entryInput.focus()
  }
  let keyVisible=false, storedKey=null
  const toggleKey=form.querySelector('#toggle-key')
  if (toggleKey) toggleKey.onclick=async()=>{
    if (!keyVisible && storedKey===null) {
      toggleKey.disabled=true
      try {
        const data=await api('channel/key',{id:entry.id})
        storedKey=data.key
      } catch(error) {
        toast(error.message)
        toggleKey.disabled=false
        return
      }
      toggleKey.disabled=false
    }
    if (!keyVisible) {
      keyVisible=true
      if (!fields.key.value) fields.key.value=storedKey
      fields.key.type='text'
    } else {
      keyVisible=false
      if (fields.key.value===storedKey) fields.key.value=''
      fields.key.type='password'
    }
    toggleKey.textContent=keyVisible?'隐藏密钥':'查看密钥'
  }
  let manual=!!entry || !!template
  function configure(current) {
    resetPicker()
    const value=fields.kind.value
    const item=state.catalog[value]
    const protocol=fields.protocol.value
    const direct=item.official && item.native.includes(protocol)
    const gateway=!direct
    const policy=policyFor(item,protocol)
    const example=protocol==='vertex'?state.catalog.vertex.example:gateway?'https://gateway.example.com':new URL(item.example).origin
    const defaultDirect=['studio','openai'].includes(value)?example:''
    const previous=fields.url.value
    const automatic=fields.url.dataset.default
    fields.url.placeholder=example
    fields.url.value=current?.url ?? (previous && previous!==automatic ? previous : defaultDirect)
    fields.url.dataset.default=defaultDirect
    fields.url.dataset.mode=gateway?'gateway':'direct'
    fields.key.value=''
    keyVisible=false
    if (toggleKey) {
      fields.key.type='password'
      toggleKey.textContent='查看密钥'
    }
    entryInput.placeholder={embeddings:'text-embedding-3-small',images:'gpt-image-1',rerank:'jina-reranker-v2-base-multilingual'}[protocol] || item.model
    const hint=(direct?'官方地址按直连，其他中转地址自动按兼容网关检测。'+
      (value==='openai'?'直连使用 OpenAI 项目 API Key。':item.hint):
      '兼容网关：请使用网关专用密钥。渠道仅表示申报来源，实际支持情况以测试为准。')
    form.querySelector('#guidance').textContent=hint+(protocol==='vertex'?
      ' 官方地址使用短期 OAuth 令牌；中转填根地址会自动补 /v1，或填完整接口地址。':
      ' 只填 HTTPS 基础地址，已含 /v1 或完整接口地址会自动规范化。')
    form.querySelector('#limits').textContent=`每个模型最多 ${requestCount(policy)} 次请求：`+policyText(policy)+(protocol==='images'?`。将实际生成 ${policy.samples} 张图片，按上游价格计费。`:'')
    renderTags(); renderMapping()
  }
  fields.protocol.value=entry?.protocol || template?.protocol || state.catalog[selectedKind].native[0]
  fields.kind.onchange=()=>{
    if (!manual) fields.protocol.value=state.catalog[fields.kind.value].native[0]
    configure()
  }
  fields.protocol.onchange=()=>{manual=true; configure()}
  configure(entry || template)
  fields.namedItem('name').focus()
}

async function launch(entries) {
  if (!entries.length || entries.some(entry=>starting.has(entry.id))) return
  entries.forEach(entry=>starting.add(entry.id))
  render()
  const errors=[]
  try {
    await Promise.all(entries.map(async entry=>{
      try {await api('run',{id:entry.id})}
      catch(error) {errors.push(`${entry.name}：${error.message}`)}
    }))
    if (state) await refresh()
  } finally {
    entries.forEach(entry=>starting.delete(entry.id))
    if (state) render()
  }
  toast(errors.join('；') || `已提交 ${entries.length} 个渠道，可继续测试其他账号`)
}

async function action(name,id) {
  if (name==='close') return modal.close()
  if (name==='page') {page=id; search=family=filter=''; return render()}
  if (name==='family') {family=id; return render()}
  if (name==='profile') return openPanel('账号设置',`<h3>${escapeHTML(state.user.username)}</h3><p>${admin?'管理员':'客户'}</p><div class="actions">${button('password','修改密码')}${button('logout','退出登录')}</div>`)
  if (name==='filter') {filter=id; return render()}
  if (name==='logout') {await api('logout',{}); return login()}
  if (name==='password') return openPanel('修改密码',`<form id="password">
    <label>当前密码<input name="current" type="password" required autocomplete="current-password"></label>
    <label>新密码<input name="password" type="password" minlength="12" maxlength="128" placeholder="至少 12 位" required autocomplete="new-password"></label>
    <button class="primary">保存并重新登录</button></form>`)
  if (name==='user') return openPanel('创建客户账号',`<form id="users">
    <label>用户名<input name="username" required minlength="2" maxlength="40" autocomplete="off"></label>
    <label>初始密码<input name="password" type="password" minlength="12" maxlength="128" placeholder="至少 12 位" required autocomplete="new-password"></label>
    <button class="primary">创建账号</button></form>`)
  if (name==='access') {
    const user = state.users.find(item=>item.id===Number(id))
    if (user.active && !confirm('停用将结束该客户的登录并撤销公开链接，确认停用？')) return
    await api('access',{id:user.id,active:!user.active})
    return refresh()
  }
  if (name==='add') return channelForm(null,id || Object.keys(state.catalog).find(key=>state.catalog[key].family===family) || 'openai')
  const entry=state.channels.find(item=>item.id===id)
  if (name==='edit') return channelForm(entry,entry.kind)
  if (name==='reuse') {
    const target=state.runs.find(item=>item.id===Number(id))
    if (!target || busy(target)) return
    if (target.protocol==='images' && !confirm(`完整重测将重新发起全部检测项，可能产生图片生成费用。继续？`)) return
    try {
      await api('retest',{id:target.id})
      toast('已提交完整重测')
      return refresh()
    } catch(error) {
      if (!error.needKey) return toast(error.message)
      return openPanel('重测需要重新填写密钥',`<form id="retest">
        <input type="hidden" name="id" value="${target.id}">
        <div class="tip">${icon('help')}<span>这是历史测试记录，密钥未保存。请输入 API Key 后将按当前标准完整重测全部检测项。</span></div>
        <label>API Key / 访问令牌<input name="key" type="password" required autocomplete="new-password" placeholder="仅限已授权接口，不要填写账号密码或 Cookie"></label>
        <div class="actions"><button class="primary">开始完整重测</button>${button('close','取消')}</div></form>`)
    }
  }
  if (name==='copy-channel') {
    try {
      const copied=await api('channel/copy',{id:entry.id})
      toast(`已复制为「${copied.name}」`)
      return refresh()
    } catch(error) { return toast(error.message) }
  }
  if (name==='remove' && confirm(`移除「${entry.name}」的渠道配置？密钥将随即删除，历史测试记录仍会保留。`)) {
    await api('remove',{id})
    return refresh()
  }
  if (name==='start') {
    if (entry.protocol==='images' && !confirm(`本次将发起 ${entry.models.length*state.catalog[entry.kind].policy.samples} 次图片生成请求，可能产生费用。继续？`)) return
    return launch([entry])
  }
  if (name==='all') {
    const entries=state.channels.filter(item=>!item.run_id && !starting.has(item.id))
    const requests=entries.reduce((total,item)=>{
      const policy=policyFor(state.catalog[item.kind],item.protocol)
      return total+item.models.length*requestCount(policy)
    },0)
    const images=entries.filter(item=>item.protocol==='images').reduce((total,item)=>total+item.models.length*state.catalog[item.kind].policy.samples,0)
    if (confirm(`测试全部 ${entries.length} 个未测渠道（含筛选外渠道），预计 ${requests} 次请求${images?`，其中图片生成 ${images} 次`:''}，可能产生费用。继续？`)) return launch(entries)
    return
  }
  if (name==='policy') {
    const item=state.catalog[id], policy=item.policy
    const shownFlags=item.family==='Claude'?flags:Object.fromEntries(Object.entries(flags).filter(([key])=>key!=='require_signature'))
    openPanel(item.name,`<h3>渠道特征</h3><ul>${item.features.map(feature=>`<li>${escapeHTML(feature)}</li>`).join('')}</ul>
      <h3>适用探针 · ${item.probes.length} 项</h3>
      <div class="probe-tags">${item.probes.map(probe=>`<span>${escapeHTML(probe)}</span>`).join('')}</div>
      ${admin?`<form id="policy"><input type="hidden" name="kind" value="${id}">
        <h3>验收门槛</h3>
        <div class="policy-grid">${policyFields.map(([key,title,min,max])=>`<label>${title}<input type="number" required name="${key}" min="${min}" max="${max}" step="${1/scale(key)}" value="${policy[key]/scale(key)}"></label>`).join('')}</div>
        <div class="actions flag-list">${Object.entries(shownFlags).map(([key,title])=>`<label><input type="checkbox" name="${key}" ${policy[key]?'checked':''}>${title}</label>`).join('')}</div>
        <p class="muted">基础和流式分别考核成功率。首 token 或速度填 0 仅观察。P10 看低分位，建议至少 10 次流式采样。未开启流式时不考核速度与增量；速度门槛需要上游返回用量。保存后仅影响该类型的新任务；非对话协议会自动关闭流式、工具与文本探针。</p><button class="primary">保存标准</button></form>`:policyText(policy)}`)
    modal.className='drawer'
    return
  }
  if (name==='detail') {location.href='/runs/'+id; return}
  const run=state.runs.find(item=>item.id===Number(id))
  if (name==='delete') {
    if (!confirm(`删除测试记录 #${run.id}？删除后无法恢复，公开分享链接也会失效。`)) return
    await api('delete',{id:run.id})
    toast('测试记录已删除')
    return refresh()
  }
  if (name==='share') {
    if (run.shared && !confirm('重建链接将使旧链接失效，继续？')) return
    const result=await api('share',{id:run.id})
    openPanel('报告链接已生成',`<p>持有链接者可查看完整报告（检测项与原始请求/响应），7 天有效。请现在复制，关闭后无法再次读取原链接。</p>
      <input id="link" readonly value="${escapeHTML(location.origin+result.url)}">${button('copy','复制链接')}`)
    return refresh()
  }
  if (name==='copy') {
    const link=document.querySelector('#link')
    link.select()
    try {await navigator.clipboard.writeText(link.value); toast('已复制')} catch {toast('请手动复制所选链接')}
  }
  if (name==='revoke') {await api('revoke',{id:run.id}); modal.close(); toast('分享已撤销'); await refresh()}
}

document.addEventListener('click',event=>{
  const handle=event.target.closest('[data-action]')
  if (handle) action(handle.dataset.action,handle.dataset.id).catch(error=>toast(error.message))
})
modal.addEventListener('click',event=>{
  if (event.target!==modal) return
  const rect=modal.getBoundingClientRect()
  if (event.clientX<rect.left || event.clientX>rect.right || event.clientY<rect.top || event.clientY>rect.bottom) {
    modal.close()
  }
})
modal.addEventListener('close',()=>{
  if (!modal.open) {
    document.body.append(notice)
    modal.replaceChildren()
  }
})
document.addEventListener('change',event=>{
  if (event.target.id==='filter') {filter=event.target.value; render()}
})
document.addEventListener('input',event=>{
  if (event.target.id==='search') {
    search=event.target.value
    document.querySelector('#records').innerHTML=page==='overview'?channelRows():table(records())
  }
})
document.addEventListener('submit',async event=>{
  event.preventDefault()
  const form=event.target
  const endpoint=form.getAttribute('id')
  if (endpoint==='channel') form._commitEntry?.()
  let data=Object.fromEntries(new FormData(form))
  if (endpoint==='channel') {
    data.models=parseModels(data.models)
    if (!data.models.length) {toast('请至少填写一个模型'); return}
    data.mapping=JSON.parse(data.mapping_json || '{}')
    delete data.mapping_json
  }
  if (endpoint==='review') {data.id=Number(data.id); data.status=event.submitter.value}
  if (endpoint==='retest') data.id=Number(data.id)
  if (endpoint==='policy') {
    const policy={}
    for (const [key] of policyFields) policy[key]=Math.round(Number(data[key])*scale(key))
    for (const key of Object.keys(flags)) policy[key]=!!data[key]
    data={kind:data.kind,policy}
  }
  if (form.inert) return
  form.inert=true
  try {
    const saved=await api(endpoint,data)
    modal.close()
    if (endpoint==='password') {login(); toast('密码已更新，请重新登录'); return}
    if (endpoint==='channel') {page='overview'; search=filter=family=''}
    await refresh()
    if (endpoint==='channel' && event.submitter?.value==='test' && saved?.id) {
      const created=state.channels.find(item=>item.id===saved.id)
      if (created) await launch([created])
      return
    }
    if (endpoint==='channel' && event.submitter?.value==='more') channelForm(null,data.kind)
    else if (endpoint==='retest') toast('已提交完整重测')
    else if (endpoint!=='login') toast(endpoint==='channel'?'渠道已保存，可单独点击测试':'操作成功')
  } catch(error) {toast(error.message)}
  finally {form.inert=false}
})
refresh().catch(error=>{if (!app.innerHTML) toast(error.message)})
document.addEventListener('visibilitychange',()=>{
  if (state && !document.hidden) refresh().catch(error=>toast(error.message))
})
setInterval(()=>{if (state && !document.hidden) refresh().catch(error=>toast(error.message))},2000)
