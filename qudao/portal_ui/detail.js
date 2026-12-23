const page = document.querySelector('main.page')
if (page) {
  const runId = Number(page.dataset.runId)
  const status = page.dataset.status
  const doneModels = Number(page.dataset.models)
  const isPublic = page.dataset.public === '1' 

  const localize = () => {
    document.querySelectorAll('time[data-utc]').forEach(node => {
      const date = new Date(node.dataset.utc)
      if (!isNaN(date)) node.textContent = date.toLocaleString('zh-CN', { hour12: false })
    })
  }
  localize()

  const activate = index => {
    const tabs = document.querySelectorAll('[data-model-tab]')
    const panels = document.querySelectorAll('[data-model-panel]')
    if (!panels.length) return
    const target = Math.min(Math.max(index, 0), panels.length - 1)
    tabs.forEach(tab => tab.classList.toggle('active', Number(tab.dataset.modelTab) === target))
    panels.forEach(panel => panel.classList.toggle('active', Number(panel.dataset.modelPanel) === target))
    history.replaceState(null, '', '#model-' + target)
  }
  document.querySelectorAll('[data-model-tab]').forEach(tab => {
    tab.addEventListener('click', () => activate(Number(tab.dataset.modelTab)))
  })
  const hash = location.hash.match(/^#model-(\d+)$/)
  if (hash) activate(Number(hash[1]))

  const api = async (path, data) => {
    const response = await fetch('/api/' + path, data === undefined ? {} : {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(data)
    })
    if (response.status === 401) {
      location.href = '/'
      throw Error('请重新登录')
    }
    const result = await response.json()
    if (!response.ok) {
      const error = Error(result.error || '请求失败')
      error.needKey = !!result.need_key
      throw error
    }
    return result
  }

  if (!isPublic && ['queued', 'running'].includes(status)) {
    const timer = setInterval(async () => {
      try {
        const { run } = await api('run/' + runId + '?lite=1')
        if (!['queued', 'running'].includes(run.status)) {
          clearInterval(timer)
          location.reload()
          return
        }
        const count = run.result?.models?.length || 0
        if (count !== doneModels) {
          clearInterval(timer)
          location.reload()
          return
        }
        const label = document.querySelector('#live-progress b')
        if (label) label.textContent = run.progress || (run.status === 'queued' ? '排队等待中' : `已测 ${count}/${run.models.length}`)
      } catch (error) {
        if (!document.hidden) console.warn(error)
      }
    }, 2000)
    window.addEventListener('beforeunload', () => clearInterval(timer))
  }

  document.querySelectorAll('pre.json-body').forEach(node => {
    const text = node.textContent.trim()
    if (!text.startsWith('{') && !text.startsWith('[')) return
    try { node.textContent = JSON.stringify(JSON.parse(text), null, 2) } catch {}
  })

  const escapeNodeText = value => value.replace(/[&<>]/g, char => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;' }[char]))
  document.querySelectorAll('[data-reply-box]').forEach(box => {
    const replyNode = box.querySelector('.reply-text')
    const reply = replyNode ? replyNode.textContent.trim() : ''
    const body = box.closest('.pane')?.querySelector('pre.response-body')
    if (!reply || !body) return
    const text = body.textContent
    const escaped = JSON.stringify(reply).slice(1, -1)
    const needle = text.includes(reply) ? reply : (text.includes(escaped) ? escaped : '')
    if (!needle) return
    let remaining = text
    let html = ''
    let index
    while ((index = remaining.indexOf(needle)) >= 0) {
      html += escapeNodeText(remaining.slice(0, index))
      html += '<mark class="reply-mark">' + escapeNodeText(needle) + '</mark>'
      remaining = remaining.slice(index + needle.length)
    }
    html += escapeNodeText(remaining)
    body.innerHTML = html
  })

  document.addEventListener('click', event => {
    const toggle = event.target.closest('[data-exchange]')
    if (!toggle) return
    const open = toggle.dataset.exchange === 'open'
    document.querySelectorAll('.model-panel.active details.exchange').forEach(item => {
      item.open = open
    })
  })

  const copyText = text => {
    const area = document.createElement('textarea')
    area.value = text
    area.setAttribute('readonly', '')
    area.style.position = 'fixed'
    area.style.left = '-9999px'
    area.style.top = '0'
    document.body.append(area)
    area.focus()
    area.select()
    area.setSelectionRange(0, area.value.length)
    let done = false
    try { done = document.execCommand('copy') } catch {}
    area.remove()
    if (done) return Promise.resolve(true)
    if (window.isSecureContext && navigator.clipboard?.writeText) {
      return navigator.clipboard.writeText(text).then(() => true, () => false)
    }
    return Promise.resolve(false)
  }

  document.addEventListener('click', async event => {
    const copy = event.target.closest('[data-copy]')
    if (!copy) return
    const block = copy.closest('.code-block')
    const pre = block?.querySelector('pre')
    if (!pre) return
    const okay = await copyText(pre.textContent)
    copy.textContent = okay ? '已复制' : '复制失败'
    copy.classList.toggle('done', okay)
    setTimeout(() => {
      if (copy.isConnected) { copy.textContent = '复制'; copy.classList.remove('done') }
    }, 1500)
  })

  if (!isPublic) {
    document.addEventListener('click', async event => {
      const button = event.target.closest('[data-action]')
      if (!button) return
      const action = button.dataset.action
      if (action === 'retest') {
        if (!confirm('将重新执行全部检测项并覆盖当前结果，继续？')) return
        button.disabled = true
        try {
          await api('retest', { id: runId })
          location.reload()
        } catch (error) {
          if (error.needKey) {
            const key = prompt('该渠道密钥未保存，请重新输入 API Key 后完整重测：')
            if (key) {
              try {
                await api('retest', { id: runId, key })
                location.reload()
                return
              } catch (retryError) { alert(retryError.message) }
            }
          } else alert(error.message)
          button.disabled = false
        }
      } else if (action === 'delete') {
        if (!confirm(`删除测试记录 #${runId}？删除后无法恢复，公开分享链接也会失效。`)) return
        button.disabled = true
        try {
          await api('delete', { id: runId })
          location.href = '/'
        } catch (error) {
          alert(error.message)
          button.disabled = false
        }
      } else if (action === 'share') {
        if (button.dataset.confirm === '1' && !confirm('重建链接将使旧链接失效，继续？')) return
        button.disabled = true
        try {
          const result = await api('share', { id: runId })
          const box = document.querySelector('#share-box')
          const input = document.querySelector('#share-url')
          input.value = location.origin + result.url
          box.hidden = false
          input.select()
          try { await navigator.clipboard.writeText(input.value) } catch {}
          button.dataset.confirm = '1'
        } catch (error) {
          alert(error.message)
        } finally {
          button.disabled = false
        }
      } else if (action === 'revoke') {
        if (!confirm('撤销后公开分享链接将立即失效，继续？')) return
        try {
          await api('revoke', { id: runId })
          location.reload()
        } catch (error) {
          alert(error.message)
        }
      } else if (action === 'copy') {
        const input = document.querySelector('#share-url')
        input.select()
        try {
          await navigator.clipboard.writeText(input.value)
          button.textContent = '已复制'
        } catch {
          button.textContent = '请手动复制'
        }
      }
    })

    const rerun = document.querySelector('#rerun')
    if (rerun) {
      const boxes = [...rerun.querySelectorAll('input[name="groups"]')]
      const toggles = [
        [rerun.querySelector('[data-rerun-all]'), true],
        [rerun.querySelector('[data-rerun-none]'), false]
      ]
      toggles.forEach(([button, checked]) => {
        if (!button) return
        button.addEventListener('click', () => boxes.forEach(box => { box.checked = checked }))
      })
      rerun.addEventListener('submit', async event => {
        event.preventDefault()
        const groups = boxes.filter(box => box.checked).map(box => box.value)
        if (!groups.length) { alert('请至少勾选一项检测指标'); return }
        const buttons = rerun.querySelectorAll('button')
        buttons.forEach(item => { item.disabled = true })
        try {
          await api('rerun', { id: runId, groups })
          location.reload()
        } catch (error) {
          alert(error.message)
          buttons.forEach(item => { item.disabled = false })
        }
      })
    }

    const review = document.querySelector('#review')
    if (review) {
      review.addEventListener('submit', async event => {
        event.preventDefault()
        const data = Object.fromEntries(new FormData(review))
        const buttons = review.querySelectorAll('button')
        buttons.forEach(button => button.disabled = true)
        try {
          await api('review', { id: runId, status: event.submitter.value, note: data.note || '' })
          location.reload()
        } catch (error) {
          alert(error.message)
          buttons.forEach(button => button.disabled = false)
        }
      })
    }
  }
}
