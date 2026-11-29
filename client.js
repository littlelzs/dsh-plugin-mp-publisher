/**
 * Client 侧：侧边栏入口 + 右侧参数抽屉
 *
 * 这版改了什么（相对 1.0 挂在输入框下方那个按钮）：
 *   1) 入口搬到侧边栏底部 Settings 旁（slot: sidebar.footer.action），宽/窄两态都好看
 *   2) 点开是右侧抽屉，不是贴着输入框的小表单：参数分 5 个页签，全部可调
 *   3) 参数「本次生效」：生成的命令用 --set / --add 传，不写盘
 *      勾「设为默认」才额外跑 set_config.py 落盘（脚本自己备份 config.json）
 *   4) 只填输入框，不自动发送——发不发送由你按 Enter 决定
 *
 * 为什么要一个看不见的桥（ComposerBridge）：
 *   sidebar.footer.action 是 root 作用域，拿不到 inputActions；
 *   conversation.composer.dock 是 session 作用域，standardProps 里有 inputActions。
 *   所以在 composer 里挂一个渲染 null 的组件，把 inputActions 存到模块级桥上，
 *   抽屉通过桥写输入框。两边同一个 bundle，共享模块作用域，不需要 Host RPC。
 *
 * 用到的 Client API（都是从 cordis_inspect 现查的，不是猜的）：
 *   ctx.slots.inject / ctx.slots.register        注册槽位
 *   ctx.effect(() => styles.insert(css))         注入包内样式并自动回收
 *   sidebar.footer.action ownerProps            { wide: boolean }
 *   conversation.composer.dock standardProps    { inputActions, sessionId }
 *   ReactDOM.createPortal(node, document.body)  固定浮层必须 portal 到 body
 */

window.__ModuleLoader__.load({
  id: 'dsh-plugin-mp-publisher',
  factory(require) {
    const React = require('react')
    const ReactDOM = require('react-dom')
    const h = React.createElement

    // ---------------------------------------------------------------- 常量
    // 项目根目录由服务端 /mp-publisher/config 的 projectDir 字段提供；
    // 这里只是 fetch 拿到之前的兜底，不写死任何人的本机路径。
    let PROJECT_DIR = '.'

    // 主动向服务端要一次项目根目录，刷新后也能拿到。
    // 拿不到就退回 '.'，用户在项目根下执行命令照样成立。
    function syncProjectDir() {
      try {
        fetch('/mp-publisher/config')
          .then((r) => r.json())
          .then((d) => { if (d && d.ok && d.projectDir) PROJECT_DIR = d.projectDir })
          .catch(() => { /* 保持兜底值 */ })
      } catch (e) { /* 非浏览器环境忽略 */ }
    }
    syncProjectDir()
    const LS_STATE = 'mp-publisher.state.v2'
    const LS_WIDTH = 'mp-publisher.width.v2'

    // 与 config.json 的默认值保持一致；面板只负责「这一次」怎么跑
    const DEFAULTS = {
      topic: '',
      angle: '',
      words: 1200,
      style: 'mixed',
      temperature: 0.8,
      theme: 'grace',
      color: '#1a6d3c',
      aiCover: true,
      steps: 4,
      cfgScale: 1.5,
      maskDepth: 232,
      humanize: true,
      tolerance: ['干净', '轻度'],
      rewriteRounds: 4,
      minWords: 500,
      stopAt: 'draft',
      dryRun: false,
      saveAsDefault: false,
      author: '',
    }

    const TOLERANCE = ['干净', '轻度', '中度']
    const SWATCHES = ['#1a6d3c', '#0b5cd5', '#a3542a', '#6f42c1', '#0f766e', '#b91c1c']

    // ---------------------------------------------------------------- 桥
    // 抽屉（root 作用域）靠这个拿到输入框接口
    const bridge = { actions: null, sessionId: null }

    function ComposerBridge(props) {
      React.useEffect(() => {
        bridge.actions = props.inputActions || null
        bridge.sessionId = props.sessionId || null
        return () => {
          if (bridge.actions === props.inputActions) {
            bridge.actions = null
            bridge.sessionId = null
          }
        }
      }, [props.inputActions, props.sessionId])
      return null
    }

    // ---------------------------------------------------------------- 命令拼装
    // 命令走 cmd：参数值里的半角双引号一律换成单引号，避免嵌套引号把命令行切碎
    function sanitize(text) {
      return String(text || '').replace(/["\r\n\t]+/g, ' ').replace(/\s{2,}/g, ' ').trim()
    }

    function q(value) {
      return '"' + String(value) + '"'
    }

    // 标量覆盖：json 能解析的（true/false/数字）会按类型落进 config，解析不了就是字符串
    function setFlags(s) {
      const out = [
        ['写作.温度', String(s.temperature)],
        ['写作.文风', s.style],
        ['写作.最多重写轮次', String(s.rewriteRounds)],
        ['降AI味.启用', s.humanize ? 'true' : 'false'],
        ['质检.最少字数', String(s.minWords)],
        ['排版.主题', s.theme],
        ['排版.主色', s.color],
        ['封面.启用AI配图', s.aiCover ? 'true' : 'false'],
        ['封面.采样步数', String(s.steps)],
        ['封面.CFG', String(s.cfgScale)],
        ['封面.遮罩深度', String(s.maskDepth)],
      ]
      const author = sanitize(s.author)
      if (author) out.push(['微信.作者名', author])
      return out
    }

    // 列表追加：容忍等级是多选，用 --add 一项一项加，避开命令行里的 JSON 转义地狱
    function addFlags(s) {
      if (!s.humanize) return []
      const picked = (s.tolerance && s.tolerance.length ? s.tolerance : ['干净'])
      return picked.map((v) => ['降AI味.容忍等级', v])
    }

    function flagString(pairs, flag) {
      return pairs.map(([k, v]) => flag + ' ' + q(k + '=' + v)).join(' ')
    }

    function buildPublishArgs(s) {
      const parts = ['--topic', q(sanitize(s.topic))]
      const angle = sanitize(s.angle)
      if (angle) parts.push('--angle', q(angle))
      parts.push('--words', String(s.words))
      parts.push('--style', s.style, '--theme', s.theme, '--color', q(s.color))
      if (!s.aiCover) parts.push('--no-ai-cover')
      if (s.stopAt !== 'draft') parts.push('--stop-at', s.stopAt)
      if (s.dryRun) parts.push('--dry-run')
      setFlags(s).forEach(([k, v]) => parts.push('--set', q(k + '=' + v)))
      addFlags(s).forEach(([k, v]) => parts.push('--add', q(k + '=' + v)))
      return parts.join(' ')
    }

    function buildCommand(s) {
      const lines = ['帮我写一篇公众号文章，进草稿箱。', '']
      lines.push('题材：' + sanitize(s.topic))
      if (sanitize(s.angle)) lines.push('角度：' + sanitize(s.angle))
      lines.push('目标字数：' + s.words)
      lines.push('')

      if (s.saveAsDefault) {
        lines.push('① 先把这次调好的参数存成默认（脚本会自动备份 config.json）：')
        lines.push('cd ' + q(PROJECT_DIR))
        lines.push('python scripts\\set_config.py ' + flagString(setFlags(s), '--set') +
          (addFlags(s).length ? ' ' + flagString(addFlags(s), '--add') : ''))
        lines.push('')
        lines.push('② 再用同样的参数跑一次：')
      }

      lines.push('cd ' + q(PROJECT_DIR))
      lines.push('python scripts\\publish.py ' + buildPublishArgs(s))
      lines.push('')
      lines.push('跑完把标题、字数、AI味等级、media_id 告诉我；中途报错就贴最后 20 行日志。')
      return lines.join('\n')
    }

    // ---------------------------------------------------------------- 小控件
    function LabelRow(props) {
      return h('div', { className: 'mp-labelrow' },
        h('span', { className: 'mp-label' }, props.label),
        props.right != null ? h('span', { className: 'mp-value' }, props.right) : null,
      )
    }

    function Slider(props) {
      return h('div', { className: 'mp-field' },
        h(LabelRow, { label: props.label, right: props.value + (props.suffix || '') }),
        h('input', {
          className: 'mp-range',
          type: 'range',
          min: props.min,
          max: props.max,
          step: props.step || 1,
          value: props.value,
          'aria-label': props.label,
          onChange: (e) => props.onChange(Number(e.target.value)),
        }),
      )
    }

    function Segmented(props) {
      return h('div', { className: 'mp-seg', role: 'group', 'aria-label': props.label }, props.options.map((o) =>
        h('button', {
          key: o.value,
          type: 'button',
          'data-active': String(o.value === props.value),
          onClick: () => props.onChange(o.value),
        }, o.label),
      ))
    }

    function SwitchRow(props) {
      return h('div', { className: 'mp-field' },
        h('div', { className: 'mp-row' },
          h('span', { className: 'mp-label' }, props.label),
          h('button', {
            type: 'button',
            className: 'mp-switch',
            role: 'switch',
            'aria-checked': String(!!props.checked),
            'aria-label': props.label,
            onClick: () => props.onChange(!props.checked),
          }),
        ),
        props.hint ? h('span', { className: 'mp-note' }, props.hint) : null,
      )
    }

    function PenIcon() {
      return h('svg', { width: 16, height: 16, viewBox: '0 0 24 24', fill: 'none', 'aria-hidden': 'true' },
        h('path', {
          d: 'M4 20h4L20 8a2.8 2.8 0 0 0-4-4L4 16v4Z',
          stroke: 'currentColor',
          strokeWidth: 1.7,
          strokeLinecap: 'round',
          strokeLinejoin: 'round',
        }),
        h('path', { d: 'M14.5 5.5 18.5 9.5', stroke: 'currentColor', strokeWidth: 1.7, strokeLinecap: 'round' }),
      )
    }

    // ---------------------------------------------------------------- 持久化
    function readState() {
      try {
        const raw = window.localStorage.getItem(LS_STATE)
        if (!raw) return { ...DEFAULTS }
        const parsed = JSON.parse(raw)
        // 只认已知字段，防止旧版本残留字段污染状态
        const next = { ...DEFAULTS }
        Object.keys(DEFAULTS).forEach((k) => {
          if (parsed && Object.prototype.hasOwnProperty.call(parsed, k)) next[k] = parsed[k]
        })
        if (!Array.isArray(next.tolerance) || !next.tolerance.length) next.tolerance = ['干净', '轻度']
        return next
      } catch (e) {
        return { ...DEFAULTS }
      }
    }

    function readWidth() {
      try {
        const v = Number(window.localStorage.getItem(LS_WIDTH))
        if (Number.isFinite(v) && v >= 340 && v <= 760) return v
      } catch (e) { /* localStorage 不可用时用默认宽度 */ }
      return 420
    }

    // ---------------------------------------------------------------- 任务面板
    // 实时日志。跑的时候自动滚到底，跑完停在结果。
    // 为什么不显示完整进度条：脚本的进度是「写稿→质检→排版→封面→草稿」五步，
    // 每步耗时差异大（写稿 30s，封面 30s，其他几秒），按字符数算进度会骗人。
    // 直接给日志更诚实，用户看得到卡在哪。
    function JobPanel(props) {
      const job = props.job
      const logRef = React.useRef(null)
      // 日志折叠：null = 跟状态自动走（跑的时候展开、跑完自动收起）
      const [logChoice, setLogChoice] = React.useState(null)

      React.useEffect(() => {
        const el = logRef.current
        if (el && typeof el.scrollTop === 'number') el.scrollTop = el.scrollHeight
      }, [job && job.log])

      const stateText = {
        running: '执行中',
        retrying: '重试中',
        done: '完成',
        failed: '失败',
        cancelled: '已取消',
        empty: '选题池空了',
        no_direction: '还没填方向',
      }[job.state] || job.state

      // 任务类型标签，让用户一眼看出这是拟题、采集还是出稿
      const kindText = { collect: '补料', auto: '自动出稿', publish: '手填题材' }[job.kind] || ''

      const r = job.result || {}
      const lines = String(job.log || '').split(/\r?\n/)
      // 只渲染尾部 300 行，避免长日志把 DOM 撑爆
      const tailLines = lines.length > 300 ? lines.slice(-300) : lines

      // 折叠逻辑：跑着/失败时默认展开，跑完默认收起；用户点过就以用户为准
      const running = job.state === 'running' || job.state === 'retrying'
      const autoOpen = running || job.state === 'failed'
      const logOpen = logChoice === null ? autoOpen : logChoice
      const lastLine = (() => {
        for (let i = tailLines.length - 1; i >= 0; i -= 1) {
          const t = tailLines[i].trim()
          if (t) return t
        }
        return ''
      })()

      return h('div', { className: 'mp-job', 'data-state': job.state },
        h('div', { className: 'mp-jobhead' },
          h('span', { className: 'mp-jobstate' }, stateText),
          kindText ? h('span', { className: 'mp-jobkind' }, kindText) : null,
          h('span', { className: 'mp-jobid' }, job.id ? job.id.slice(-11) : ''),
          lastLine
            ? h('button', {
              type: 'button',
              className: 'mp-logtoggle',
              'data-open': logOpen ? '1' : '0',
              title: logOpen ? '收起日志' : '展开日志',
              onClick: () => setLogChoice(!logOpen),
            }, logOpen ? '日志 ▾' : '日志 ▸')
            : null,
          (job.state === 'running' || job.state === 'retrying')
            ? h('button', { type: 'button', className: 'mp-jobcancel', onClick: props.onCancel }, '取消')
            : null,
        ),

        job.state === 'done' && job.kind === 'collect' ? h('div', { className: 'mp-jobresult' },
          h('div', { className: 'mp-kv' },
            h('span', null, '新增'),
            h('b', null, String(r.added_count ?? r.candidates_found ?? r.would_add ?? 0) + ' 条')),
          h('div', { className: 'mp-kv' },
            h('span', null, '池子现在'),
            h('b', null, String(r.pool_pending ?? 0) + ' 条待用 / 共 ' + String(r.pool_total ?? 0))),
          // 拟出来的题目直接列出来，不用切页签就能看
          (r.proposed && r.proposed.length) ? h('div', { className: 'mp-proposed' },
            r.proposed.map((t, i) => h('div', { key: i, className: 'mp-proposeditem' }, '· ' + t)),
          ) : null,
          h('div', { className: 'mp-jobtip' }, '切到「内容」页签，右上角能看到最新条数'),
        ) : null,

        job.state === 'done' && r.title ? h('div', { className: 'mp-jobresult' },
          // 自动模式下，把「这条从哪来的」也显示出来
          r.auto && r.auto.topic_id ? h('div', { className: 'mp-kv' },
            h('span', null, '选题'),
            h('b', null, r.auto.topic_id + (r.auto.marked_used === 'true' ? ' · 已标记已用' : ''))) : null,
          h('div', { className: 'mp-kv' }, h('span', null, '标题'), h('b', null, r.title)),
          r.chars ? h('div', { className: 'mp-kv' }, h('span', null, '字数'), h('b', null, String(r.chars) + ' 汉字')) : null,
          r.ai_taste ? h('div', { className: 'mp-kv' }, h('span', null, 'AI 味'), h('b', null, r.ai_taste)) : null,
          r.media_id ? h('div', { className: 'mp-kv' }, h('span', null, 'media_id'), h('code', null, String(r.media_id).slice(0, 22) + '…')) : null,
          h('div', { className: 'mp-jobtip' }, '到公众号后台 → 草稿箱 → 预览核对 → 你自己点群发'),
        ) : null,

        // 选题池空：不是故障，提示去补料
        job.state === 'empty' ? h('div', { className: 'mp-jobempty' },
          h('div', null, '选题池没有待用的题材了。'),
          h('div', { className: 'mp-jobtip' },
            '点左边「按方向拟题」让 AI 拟一批，或直接编辑 topics.json 手加几条。'),
        ) : null,

        // 还没填方向：拟题没法做，指路到「范围」页签
        job.state === 'no_direction' ? h('div', { className: 'mp-jobempty' },
          h('div', null, '还没填「账号方向」。'),
          h('div', { className: 'mp-jobtip' },
            '切到「范围」页签，写一句这个号写什么（例：面向普通人的 AI 工具实用教程），保存后再点拟题。'),
        ) : null,

        job.state === 'failed' && job.error ? h('pre', { className: 'mp-joberr' }, job.error) : null,

        // 收起时只留最后一行，占一行高度，不再把抽屉撑长
        !logOpen && lastLine
          ? h('div', { className: 'mp-joblastline', title: '点右上「日志 ▸」展开' }, lastLine)
          : null,

        logOpen ? h('pre', { className: 'mp-joblog', ref: logRef }, tailLines.join('\n')) : null,
      )
    }

    // ---------------------------------------------------------------- 抽屉
    function PublisherDrawer(props) {
      const open = props.open
      const onClose = props.onClose
      const [s, setS] = React.useState(readState)
      const [tab, setTab] = React.useState('content')
      const [error, setError] = React.useState('')
      const [notice, setNotice] = React.useState('')
      const [width, setWidth] = React.useState(readWidth)
      // 自动执行：当前任务、轮询状态、选题池
      const [job, setJob] = React.useState(null)
      // 记录「正在跑哪一种」而不是笼统的 busy。
      // 为什么：三个按钮共用一个 busy 会让它们同时显示「执行中…」，
      // 用户分不清点的是哪个、跑的是哪个。存 kind 就能各显示各的。
      const [runningKind, setRunningKind] = React.useState(null) // null | 'auto' | 'manual' | 'collect'
      const busy = !!runningKind
      const [topics, setTopics] = React.useState(null)
      // 池子全量（含已用），供「选题池」列表展示；topics 只用于计数
      const [pool, setPool] = React.useState([])
      const [pickId, setPickId] = React.useState('')     // 手选的那一条
      const [source, setSource] = React.useState('manual') // 题材来源：manual 手填 / pool 选题池
      const [newTopic, setNewTopic] = React.useState('')   // 手打入口的输入值
      // 选题范围：从 config.json 读写。单独存，因为它不是「本次参数」而是长期业务设定。
      const [sc, setSc] = React.useState({ enabled: false, direction: '', must: [], deny: [], minRel: 25 })
      const [scLoaded, setScLoaded] = React.useState(false)
      const topicRef = React.useRef(null)

      const patch = React.useCallback((kv) => setS((prev) => ({ ...prev, ...kv })), [])
      const patchScope = React.useCallback((kv) => setSc((prev) => ({ ...prev, ...kv })), [])

      // 逗号/顿号/换行都当分隔符，方便直接粘一串词
      function splitWords(text) {
        return String(text || '')
          .split(/[,，、\n]+/)
          .map((x) => x.trim())
          .filter(Boolean)
      }

      // 打开抽屉时读一次范围配置
      React.useEffect(() => {
        if (!open || scLoaded) return undefined
        let alive = true
        fetch('/mp-publisher/scope')
          .then((r) => r.json())
          .then((d) => {
            if (!alive || !d.ok) return
            setSc(d.scope)
            setScLoaded(true)
          })
          .catch(() => { if (alive) setScLoaded(true) })
        return () => { alive = false }
      }, [open, scLoaded])

      // 轮询当前任务。running/retrying 时 1 秒一次，其余停止。
      // 为什么轮询不用 SSE：DSH 的 webServer 是普通 HTTP handler，轮询实现最简单、
      // 断线自动恢复，日志量也不大。
      React.useEffect(() => {
        if (!job || !job.id) return undefined
        if (job.state !== 'running' && job.state !== 'retrying') return undefined
        let alive = true
        let timer = null
        const tick = () => {
          fetch('/mp-publisher/jobs?id=' + encodeURIComponent(job.id))
            .then((r) => r.json())
            .then((d) => {
              if (!alive || !d.ok) return
              setJob(d.job)
              if (d.job.state === 'running' || d.job.state === 'retrying') {
                timer = window.setTimeout(tick, 1000)
              } else {
                setRunningKind(null)
                // 任务跑完：池子可能变了（拟题新增 / 手选那条被标记已用），刷一次
                if (d.job.kind === 'collect' || d.job.kind === 'publish' || d.job.kind === 'auto') {
                  fetch('/mp-publisher/topics').then((r) => r.json())
                    .then((x) => applyPool(x)).catch(() => {})
                }
              }
            })
            .catch(() => { if (alive) timer = window.setTimeout(tick, 2500) })
        }
        timer = window.setTimeout(tick, 600)
        return () => { alive = false; if (timer) window.clearTimeout(timer) }
      }, [job && job.id, job && job.state])

      // 打开抽屉时拉一次选题池（「用选题池」模式要用）
      React.useEffect(() => {
        if (!open || topics) return undefined
        let alive = true
        fetch('/mp-publisher/topics')
          .then((r) => r.json())
          .then((d) => { if (alive) applyPool(d) })
          .catch(() => { if (alive) setTopics({ ok: false, topics: [] }) })
        return () => { alive = false }
      }, [open, topics])

      React.useEffect(() => {
        try { window.localStorage.setItem(LS_STATE, JSON.stringify(s)) } catch (e) { /* 忽略 */ }
      }, [s])

      React.useEffect(() => {
        try { window.localStorage.setItem(LS_WIDTH, String(width)) } catch (e) { /* 忽略 */ }
      }, [width])

      // Esc 关抽屉；只在打开时挂监听，关掉立刻摘（在捕获阶段拦，避免被别的监听抢走）
      React.useEffect(() => {
        if (!open) return undefined
        const onKey = (e) => {
          if (e.key === 'Escape') {
            e.stopPropagation()
            onClose()
          }
        }
        document.addEventListener('keydown', onKey, true)
        return () => document.removeEventListener('keydown', onKey, true)
      }, [open, onClose])

      // 打开时把焦点放到题材上，直接就能打字
      React.useEffect(() => {
        if (!open) return undefined
        const id = window.setTimeout(() => {
          if (topicRef.current && typeof topicRef.current.focus === 'function') topicRef.current.focus()
        }, 60)
        return () => window.clearTimeout(id)
      }, [open])

      function startResize(e) {
        e.preventDefault()
        const onMove = (ev) => setWidth(Math.max(340, Math.min(760, window.innerWidth - ev.clientX)))
        const onUp = () => {
          window.removeEventListener('mousemove', onMove)
          window.removeEventListener('mouseup', onUp)
        }
        window.addEventListener('mousemove', onMove)
        window.addEventListener('mouseup', onUp)
      }

      function validate() {
        if (!sanitize(s.topic)) return '题材不能为空'
        if (!(s.words >= 400 && s.words <= 3000)) return '目标字数要在 400–3000 之间'
        if (s.humanize && (!s.tolerance || !s.tolerance.length)) return '开了降AI味就至少选一个容忍等级'
        return ''
      }

      // ---------------------------------------------------------------- 选题池
      function applyPool(d) {
        if (!d || !d.ok) return
        setTopics(d)
        const all = Array.isArray(d.all) ? d.all : (d.topics || [])
        setPool(all)
        // 被删掉的还被选着就清空选择
        setPickId((cur) => (all.some((t) => String(t.id) === String(cur)) ? cur : ''))
      }

      function reloadPool() {
        return fetch('/mp-publisher/topics')
          .then((r) => r.json())
          .then((d) => { applyPool(d); return d })
          .catch(() => null)
      }

      function poolPost(body) {
        return fetch('/mp-publisher/topics', {
          method: 'POST',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify(body),
        }).then((r) => r.json())
      }

      // 手打入口：把自己想的题材直接塞进池子
      function addToPool() {
        const title = sanitize(newTopic)
        if (!title) { setError('先写一句题材再加'); return }
        setError('')
        setNotice('')
        poolPost({ op: 'add', topic: title, angle: sanitize(s.angle) })
          .then((d) => {
            if (!d.ok) throw new Error(d.error || '加入失败')
            applyPool(d)
            setNewTopic('')
            setSource('pool')
            setPickId(String(d.item.id))
            setNotice('已加入选题池：' + String(d.item.id) + '（已选中）')
          })
          .catch((e) => setError('加入选题池失败：' + (e && e.message ? e.message : String(e))))
      }

      function removeFromPool(id) {
        poolPost({ op: 'remove', id })
          .then((d) => {
            if (!d.ok) throw new Error(d.error || '删除失败')
            applyPool(d)
            setNotice('已从池子删掉 ' + id)
          })
          .catch((e) => setError('删除失败：' + (e && e.message ? e.message : String(e))))
      }

      // 手选一条：同时把题材/角度写进表单，方便你先看一眼再决定跑不跑
      function chooseTopic(item) {
        setPickId(String(item.id))
        setSource('pool')
        patch({ topic: titleOf(item), angle: String(item.angle || '') })
        setError('')
      }

      function titleOf(item) {
        return String(item.topic || item.title || item.标题 || item.题材 || '').trim()
      }

      // 用手选的那条出稿（池子里挑，跑成功才标记已用）
      function runPicked() {
        if (busy) return
        const item = pool.find((t) => String(t.id) === String(pickId))
        if (!item) { setError('先在下面列表里点一条题材'); return }
        const problem = validate()
        if (problem && !titleOf(item)) { setError(problem); return }

        setRunningKind('manual')
        setError('')
        setNotice('')
        setJob(null)

        fetch('/mp-publisher/run', {
          method: 'POST',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify({
            topicId: String(item.id),
            topic: titleOf(item),
            angle: sanitize(s.angle) || String(item.angle || ''),
            words: s.words,
            style: s.style,
            temperature: s.temperature,
            theme: s.theme,
            color: s.color,
            noAiCover: s.aiCover === false,
            steps: s.steps,
            cfgScale: s.cfgScale,
            maskDepth: s.maskDepth,
            humanize: s.humanize,
            tolerance: s.tolerance,
            rewriteRounds: s.rewriteRounds,
            minWords: s.minWords,
            stopAt: s.stopAt,
            dryRun: s.dryRun,
            author: s.author,
          }),
        })
          .then((r) => r.json())
          .then((d) => {
            if (!d.ok) throw new Error(d.error || '启动失败')
            setJob(d.job)
            setNotice('用 ' + item.id + ' 出稿：' + titleOf(item).slice(0, 26))
          })
          .catch((e) => {
            setRunningKind(null)
            setError('启动失败：' + (e && e.message ? e.message : String(e)))
          })
      }

      // 保存范围到 config.json
      function saveScope() {
        setError('')
        setNotice('')
        fetch('/mp-publisher/scope', {
          method: 'POST',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify({
            enabled: !!sc.enabled,
            direction: sc.direction || '',
            must: sc.must || [],
            deny: sc.deny || [],
            minRel: sc.minRel || 25,
          }),
        })
          .then((r) => r.json())
          .then((d) => {
            if (!d.ok) throw new Error(d.error || '保存失败')
            setNotice('范围已保存' + (sc.enabled ? '（已启用）' : '（未启用，填了也不生效）'))
          })
          .catch((e) => setError('保存范围失败：' + (e && e.message ? e.message : String(e))))
      }

      // 补料：按「范围」页签填的方向拟题，写进选题池。
      // 不再默认抓 RSS —— 那三个源产出的是技术文，跟公众号写作几乎零交集。
      function runCollect(mode) {
        if (busy) return
        setRunningKind('collect')
        setError('')
        setNotice('')
        setJob(null)

        fetch('/mp-publisher/collect', {
          method: 'POST',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify({ mode: mode === 'rss' ? 'rss' : 'propose', count: 5 }),
        })
          .then((r) => r.json())
          .then((d) => {
            if (!d.ok) throw new Error(d.error || '启动失败')
            setJob(d.job)
            setNotice(d.mode === 'rss' ? '正在从 RSS 采集…' : '正在按「账号方向」拟题…')
          })
          .catch((e) => {
            setRunningKind(null)
            setError('启动失败：' + (e && e.message ? e.message : String(e)))
          })
      }

      // 自动模式：不填题材，从选题池取一条跑到草稿箱。
      // 与 runDirect 的区别：不需要题材，脚本自己选题并标记已用。
      function runAuto() {
        if (busy) return
        setRunningKind('auto')
        setError('')
        setNotice('')
        setJob(null)

        fetch('/mp-publisher/auto', {
          method: 'POST',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify({
            stopAt: s.stopAt,
            dryRun: s.dryRun,
            noAiCover: s.aiCover === false,
            angle: sanitize(s.angle),
          }),
        })
          .then((r) => r.json())
          .then((d) => {
            if (!d.ok) throw new Error(d.error || '启动失败')
            setJob(d.job)
            setNotice('自动模式已启动：从选题池取题，全自动跑到草稿箱')
          })
          .catch((e) => {
            setRunningKind(null)
            setError('启动失败：' + (e && e.message ? e.message : String(e)))
          })
      }

      // 取消正在跑的任务
      function cancelJob() {
        if (!job || !job.id) return
        fetch('/mp-publisher/cancel', {
          method: 'POST',
          headers: { 'content-type': 'application/json' },
          body: JSON.stringify({ id: job.id }),
        })
          .then((r) => r.json())
          .then((d) => {
            if (d.ok) { setJob(d.job); setRunningKind(null); setNotice('已取消') }
          })
          .catch(() => setError('取消失败'))
      }

      // 直接执行：点一下就跑脚本，不经过对话、不烧 token。
      // 这是这次改造的核心 —— 以前是「填进输入框等我读」，现在是 Client 打 Host 路由，
      // Host 起 python 子进程，日志流式回界面。
      function runDirect() {
        const problem = validate()
        if (problem) { setError(problem); setNotice(''); return }

        setRunningKind('manual')
        setError('')
        setNotice('')
        setJob(null)

        const payload = {
          topic: sanitize(s.topic),
          angle: sanitize(s.angle),
          words: s.words,
          style: s.style,
          temperature: s.temperature,
          theme: s.theme,
          color: s.color,
          aiCover: s.aiCover,
          steps: s.steps,
          cfgScale: s.cfgScale,
          maskDepth: s.maskDepth,
          humanize: s.humanize,
          tolerance: s.tolerance,
          rewriteRounds: s.rewriteRounds,
          minWords: s.minWords,
          stopAt: s.stopAt,
          dryRun: s.dryRun,
          author: sanitize(s.author),
        }

        // 「设为默认」勾了就先落盘，再跑
        const prep = s.saveAsDefault
          ? fetch('/mp-publisher/config', {
              method: 'POST',
              headers: { 'content-type': 'application/json' },
              body: JSON.stringify({
                words: s.words, style: s.style, temperature: s.temperature,
                theme: s.theme, color: s.color, aiCover: s.aiCover, steps: s.steps,
                cfgScale: s.cfgScale, maskDepth: s.maskDepth, humanize: s.humanize,
                tolerance: s.tolerance, rewriteRounds: s.rewriteRounds,
                minWords: s.minWords, author: sanitize(s.author),
              }),
            }).then((r) => r.json())
          : Promise.resolve({ ok: true })

        prep
          .then((saved) => {
            if (!saved.ok) throw new Error('保存默认值失败：' + (saved.error || '未知'))
            return fetch('/mp-publisher/run', {
              method: 'POST',
              headers: { 'content-type': 'application/json' },
              body: JSON.stringify(payload),
            })
          })
          .then((r) => r.json())
          .then((d) => {
            if (!d.ok) throw new Error(d.error || '启动失败')
            setJob(d.job)
            setNotice('已开始，下面能看到实时进度')
          })
          .catch((e) => {
            setRunningKind(null)
            setError('执行失败：' + (e && e.message ? e.message : String(e)))
          })
      }

      function fill() {
        const problem = validate()
        if (problem) { setError(problem); setNotice(''); return }
        const actions = bridge.actions
        if (!actions || typeof actions.setDraft !== 'function') {
          setError('还没接上输入框：先打开一个会话，再点这里')
          return
        }
        try {
          actions.setDraft(buildCommand(s))
          if (typeof actions.focus === 'function') { try { actions.focus() } catch (e) { /* 忽略 */ } }
          setError('')
          setNotice('已填入输入框，按 Enter 发送')
        } catch (e) {
          setError('写入输入框失败：' + (e && e.message ? e.message : String(e)))
          setNotice('')
        }
      }

      function copy() {
        const cmd = buildCommand(s)
        const done = () => { setError(''); setNotice('命令已复制到剪贴板') }
        const fail = () => { setNotice(''); setError('复制失败，展开预览手动选中吧') }
        try {
          if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(cmd).then(done).catch(fail)
          } else {
            fail()
          }
        } catch (e) {
          fail()
        }
      }

      function reset() {
        setS({ ...DEFAULTS })
        setError('')
        setNotice('已恢复默认值')
      }

      const toleranceDisabled = !s.humanize

      const pendingPool = pool.filter((t) => !t.used && !t.已用)
      const picked = pool.find((t) => String(t.id) === String(pickId)) || null

      const poolPanel = h('div', { className: 'mp-field', key: 'pool' },
        h(LabelRow, {
          label: '选题池（点一条选中，⌫ 删掉）',
          right: h('span', { className: 'mp-poolcount' },
            pendingPool.length + ' 条待用 / 共 ' + pool.length),
        }),
        pool.length
          ? h('div', { className: 'mp-poollist' },
              pool.map((t) => {
                const used = !!(t.used || t.已用)
                return h('div', {
                  key: String(t.id),
                  className: 'mp-poolrow',
                  'data-picked': String(String(t.id) === String(pickId)),
                  'data-used': String(used),
                },
                  h('button', {
                    type: 'button',
                    className: 'mp-poolpick',
                    onClick: () => chooseTopic(t),
                    title: used ? '这条已经写过了' : '用这条出稿',
                  },
                    h('span', { className: 'mp-poolid' }, String(t.id || '?')),
                    h('span', { className: 'mp-pooltitle' }, titleOf(t) || '（空）'),
                  ),
                  h('button', {
                    type: 'button',
                    className: 'mp-pooldel',
                    onClick: () => removeFromPool(t.id),
                    title: '从池子里删掉',
                    'aria-label': '删除 ' + String(t.id || ''),
                  }, '⌫'),
                )
              }),
            )
          : h('div', { className: 'mp-poolempty' }, '池子是空的：下面手打一条，或去「自动出稿」前先按方向拟题。'),

        // 手打入口：直接往池子里加
        h('div', { className: 'mp-pooladd' },
          h('input', {
            className: 'mp-input',
            value: newTopic,
            placeholder: '手打一条题材，回车加进池子',
            onChange: (e) => setNewTopic(e.target.value),
            onKeyDown: (e) => { if (e.key === 'Enter') { e.preventDefault(); addToPool() } },
          }),
          h('button', {
            type: 'button',
            className: 'mp-ghost mp-pooladdbtn',
            onClick: addToPool,
            disabled: !sanitize(newTopic),
          }, '加入选题池'),
        ),
        h('span', { className: 'mp-note' }, '「角度」会一起带进去（取上面你的角度输入框）'),
      )

      const contentTab = [
        h('div', { className: 'mp-field', key: 'source' },
          h(LabelRow, { label: '题材来源' }),
          h(Segmented, {
            value: source,
            label: '题材来源',
            options: [
              { value: 'manual', label: '手填' },
              { value: 'pool', label: '选题池' + (pendingPool.length ? ' ' + pendingPool.length : '') },
            ],
            onChange: (v) => { setSource(v); if (v === 'pool') reloadPool() },
          }),
          h('span', { className: 'mp-note' },
            source === 'pool'
              ? '在下面列表点一条 → 右下角按钮变成「用选中这条出稿」'
              : '直接在下面题材框写，右下角按钮是「用手填题材生成」'),
        ),
        source === 'pool' ? poolPanel : null,
        source === 'manual'
          ? h('div', { className: 'mp-field', key: 'topic' },
              h(LabelRow, {
                label: '题材（必填）',
                right: pendingPool.length
                  ? h('button', {
                      type: 'button',
                      className: 'mp-poollink',
                      onClick: () => { setSource('pool'); reloadPool() },
                      title: '切到选题池挑一条',
                    }, '选题池 ' + pendingPool.length + ' 条 →')
                  : null,
              }),
              h('textarea', {
                ref: topicRef,
                className: 'mp-textarea',
                rows: 3,
                value: s.topic,
                placeholder: '例：为什么自动化要先查接口权限',
                onChange: (e) => patch({ topic: e.target.value }),
                onKeyDown: (e) => { if (e.key === 'Enter' && (e.ctrlKey || e.metaKey)) runDirect() },
              }),
              h('span', { className: 'mp-note' }, 'Ctrl+Enter 直接开始生成'),
            )
          : null,
        source === 'pool' && picked
          ? h('div', { className: 'mp-field', key: 'picked' },
              h(LabelRow, { label: '已选中：' + String(picked.id || '') }),
              h('div', { className: 'mp-pickedbox' }, titleOf(picked) || '（空）'),
              picked.angle ? h('span', { className: 'mp-note' }, '角度：' + String(picked.angle)) : null,
            )
          : null,
        h('div', { className: 'mp-field', key: 'angle' },
          h(LabelRow, { label: '你的角度（不填容易写成大路货）' }),
          h('textarea', {
            className: 'mp-textarea',
            rows: 2,
            value: s.angle,
            placeholder: '例：权限决定上限，不是工具问题',
            onChange: (e) => patch({ angle: e.target.value }),
          }),
        ),
        h(Slider, {
          key: 'words',
          label: '目标字数',
          value: s.words,
          min: 400,
          max: 3000,
          step: 100,
          suffix: ' 字',
          onChange: (v) => patch({ words: v }),
        }),
        h('div', { className: 'mp-field', key: 'style' },
          h(LabelRow, { label: '文风' }),
          h(Segmented, {
            value: s.style,
            label: '文风',
            options: [{ value: 'mixed', label: '结构化' }, { value: 'casual', label: '口语随笔' }],
            onChange: (v) => patch({ style: v }),
          }),
        ),
        h(Slider, {
          key: 'temp',
          label: '温度（低更稳，高更发散）',
          value: s.temperature,
          min: 0.5,
          max: 1,
          step: 0.05,
          onChange: (v) => patch({ temperature: v }),
        }),
      ]

      const layoutTab = [
        h('div', { className: 'mp-field', key: 'theme' },
          h(LabelRow, { label: '排版主题' }),
          h(Segmented, {
            value: s.theme,
            label: '排版主题',
            options: [
              { value: 'grace', label: 'grace 优雅' },
              { value: 'default', label: 'default 科技' },
              { value: 'simple', label: 'simple 简洁' },
            ],
            onChange: (v) => patch({ theme: v }),
          }),
          h('span', { className: 'mp-note' }, 'grace 走预置模板；另两个会重跑 md2wx 换色'),
        ),
        h('div', { className: 'mp-field', key: 'color' },
          h(LabelRow, { label: '主色', right: s.color }),
          h('div', { className: 'mp-swatches' },
            SWATCHES.map((c) => h('button', {
              key: c,
              type: 'button',
              className: 'mp-swatch',
              style: { background: c },
              title: c,
              'aria-label': c,
              'data-active': String(c.toLowerCase() === String(s.color).toLowerCase()),
              onClick: () => patch({ color: c }),
            })),
            h('input', {
              className: 'mp-input mp-hex',
              value: s.color,
              spellCheck: false,
              'aria-label': '主色十六进制值',
              onChange: (e) => patch({ color: e.target.value }),
            }),
          ),
          h('span', { className: 'mp-note' }, '也用作封面强调色，要 #rrggbb 六位'),
        ),
      ]

      const coverTab = [
        h(SwitchRow, {
          key: 'ai',
          label: 'AI 配图封面',
          hint: '开：ComfyUI 生成背景（约 26 秒）｜关：纯色底 + 标题（约 0.2 秒）',
          checked: s.aiCover,
          onChange: (v) => patch({ aiCover: v }),
        }),
        h(Slider, {
          key: 'steps',
          label: '采样步数',
          value: s.steps,
          min: 1,
          max: 30,
          step: 1,
          suffix: ' 步',
          onChange: (v) => patch({ steps: v }),
        }),
        h(Slider, {
          key: 'cfg',
          label: 'CFG',
          value: s.cfgScale,
          min: 1,
          max: 8,
          step: 0.5,
          onChange: (v) => patch({ cfgScale: v }),
        }),
        h(Slider, {
          key: 'mask',
          label: '遮罩深度（越大字越清楚）',
          value: s.maskDepth,
          min: 0,
          max: 255,
          step: 8,
          onChange: (v) => patch({ maskDepth: v }),
        }),
        h('span', { className: 'mp-note', key: 'tip' }, 'Lightning LoRA：4 步 + CFG 1.5；普通模型：25 步 + CFG 6.5'),
      ]

      const qualityTab = [
        h(SwitchRow, {
          key: 'humanize',
          label: '降 AI 味检测',
          hint: '关掉省一次检测；开则等级超标会触发重写',
          checked: s.humanize,
          onChange: (v) => patch({ humanize: v }),
        }),
        h('div', { className: 'mp-field', key: 'tol', style: toleranceDisabled ? { opacity: 0.45 } : null },
          h(LabelRow, { label: '容忍等级（超过就重写）' }),
          h('div', { className: 'mp-chips' },
            TOLERANCE.map((v) => h('button', {
              key: v,
              type: 'button',
              className: 'mp-chip',
              disabled: toleranceDisabled,
              'data-active': String(s.tolerance.indexOf(v) >= 0),
              onClick: () => {
                const has = s.tolerance.indexOf(v) >= 0
                const next = has ? s.tolerance.filter((x) => x !== v) : s.tolerance.concat([v])
                patch({ tolerance: next })
              },
            }, v)),
          ),
        ),
        h(Slider, {
          key: 'rounds',
          label: '最多重写轮次',
          value: s.rewriteRounds,
          min: 1,
          max: 8,
          step: 1,
          suffix: ' 轮',
          onChange: (v) => patch({ rewriteRounds: v }),
        }),
        h(Slider, {
          key: 'min',
          label: '最少字数（质检下限）',
          value: s.minWords,
          min: 300,
          max: 1500,
          step: 50,
          suffix: ' 字',
          onChange: (v) => patch({ minWords: v }),
        }),
      ]

      const runTab = [
        h('div', { className: 'mp-field', key: 'stop' },
          h(LabelRow, { label: '跑到哪一步停' }),
          h(Segmented, {
            value: s.stopAt,
            label: '跑到哪一步停',
            options: [
              { value: 'draft', label: '进草稿箱' },
              { value: 'cover', label: '只到封面' },
              { value: 'render', label: '只排版' },
            ],
            onChange: (v) => patch({ stopAt: v }),
          }),
          h('span', { className: 'mp-note' }, '调试时先用「只排版」，几秒出结果，不烧草稿位'),
        ),
        h(SwitchRow, {
          key: 'dry',
          label: '演练模式（dry-run）',
          hint: '全流程走一遍但不真的建草稿',
          checked: s.dryRun,
          onChange: (v) => patch({ dryRun: v }),
        }),
        h('div', { className: 'mp-field', key: 'author' },
          h(LabelRow, { label: '作者名（最多 8 字，可空）' }),
          h('input', {
            className: 'mp-input',
            value: s.author,
            maxLength: 8,
            placeholder: '留空则不填 author 字段',
            onChange: (e) => patch({ author: e.target.value }),
          }),
        ),
      ]

      // 范围页签：填「这个号写什么方向」，采集时据此过滤
      const scopeTab = [
        h('div', { className: 'mp-field', key: 'scope-intro' },
          h('span', { className: 'mp-note' },
            '这里填的是「你写什么」。填了之后，采集选题只保留对得上的，跑题的会被拦掉。'),
        ),
        h('div', { className: 'mp-row', key: 'scope-enable' },
          h('span', { className: 'mp-label' }, '启用范围过滤'),
          h('button', {
            type: 'button',
            className: 'mp-switch',
            role: 'switch',
            'aria-checked': String(!!sc.enabled),
            'aria-label': '启用范围过滤',
            onClick: () => patchScope({ enabled: !sc.enabled }),
          }),
        ),
        h('div', { className: 'mp-field', key: 'scope-dir' },
          h(LabelRow, { label: '账号方向（一句话）' }),
          h('textarea', {
            className: 'mp-textarea',
            rows: 3,
            value: sc.direction || '',
            placeholder: '例：面向普通人的 AI 工具实用教程，不写底层原理和编程细节',
            onChange: (e) => patchScope({ direction: e.target.value }),
          }),
          h('span', { className: 'mp-note' }, '给我看的方向说明，也会写进配置文件'),
        ),
        h('div', { className: 'mp-field', key: 'scope-must' },
          h(LabelRow, { label: '必须要有的词（至少命中一个）' }),
          h('input', {
            className: 'mp-input',
            value: (sc.must || []).join(', '),
            placeholder: '空旷就别填；例：教程, 实测, 上手, 踩坑',
            onChange: (e) => patchScope({ must: splitWords(e.target.value) }),
          }),
          h('span', { className: 'mp-note' }, '逗号分隔。留空 = 不按词筛，只靠下面的黑名单 + 相关分'),
        ),
        h('div', { className: 'mp-field', key: 'scope-deny' },
          h(LabelRow, { label: '不要的词（命中就丢弃）' }),
          h('input', {
            className: 'mp-input',
            value: (sc.deny || []).join(', '),
            placeholder: '例：源码, JVM, 算法题, 面试, Kubernetes, LangChain',
            onChange: (e) => patchScope({ deny: splitWords(e.target.value) }),
          }),
          h('span', { className: 'mp-note' }, '逗号分隔。这是最有效的过滤器：把你不写的东西列出来'),
        ),
        h(Slider, {
          key: 'scope-minrel',
          label: '最低相关分',
          value: sc.minRel || 25,
          min: 0,
          max: 40,
          step: 5,
          suffix: ' 分',
          onChange: (v) => patchScope({ minRel: v }),
        }),
        h('div', { className: 'mp-actions', key: 'scope-actions' },
          h('button', {
            type: 'button',
            className: 'mp-primary',
            onClick: saveScope,
            disabled: busy,
          }, '保存范围'),
          h('button', {
            type: 'button',
            className: 'mp-ghost',
            onClick: () => {
              patchScope({ enabled: true })
              setTimeout(saveScope, 60)
            },
            disabled: busy,
          }, '保存并启用'),
        ),
        h('span', { className: 'mp-note', key: 'scope-hint' },
          '保存后点「采集选题」生效。想先看拦掉了什么，可以把结果里的 dropped 展开看。'),
      ]

      const TABS = [
        { key: 'content', label: '内容', body: contentTab },
        { key: 'scope', label: '范围', body: scopeTab },
        { key: 'layout', label: '排版', body: layoutTab },
        { key: 'cover', label: '封面', body: coverTab },
        { key: 'quality', label: '质检', body: qualityTab },
        { key: 'run', label: '运行', body: runTab },
      ]
      const current = TABS.filter((t) => t.key === tab)[0] || TABS[0]

      const drawer = h('aside', {
        className: 'mp-drawer',
        'data-open': String(!!open),
        'aria-hidden': String(!open),
        'aria-label': '写公众号',
        style: { '--mp-w': width + 'px' },
      },
        h('div', { className: 'mp-grip', onMouseDown: startResize, role: 'separator', 'aria-label': '拖动调整宽度' }),

        // 常驻收起把手：贴在抽屉左边缘正中，不随内容滚动消失。
        // 之前只有标题栏右上角那个 ×，用户滚到下面（运行页签很长）就找不到了。
        h('button', {
          type: 'button',
          className: 'mp-collapse',
          onClick: onClose,
          title: '收起（也可按 Esc）',
          'aria-label': '收起侧栏',
        },
          h('span', { className: 'mp-collapseicon', 'aria-hidden': 'true' }, '›'),
          h('span', { className: 'mp-collapsetext' }, '收起'),
        ),

        h('header', { className: 'mp-head' },
          h('div', { className: 'mp-headtext' },
            h('div', { className: 'mp-title' }, '写公众号'),
            h('div', { className: 'mp-sub' }, '写稿 → 质检 → 排版 → 封面 → 草稿箱'),
          ),
          h('button', { type: 'button', className: 'mp-iconbtn', onClick: onClose, 'aria-label': '关闭' }, '×'),
        ),

        h('div', { className: 'mp-tabs', role: 'tablist' },
          TABS.map((t) => h('button', {
            key: t.key,
            type: 'button',
            role: 'tab',
            className: 'mp-tab',
            'aria-selected': String(t.key === current.key),
            'data-active': String(t.key === current.key),
            onClick: () => setTab(t.key),
          }, t.label)),
        ),

        h('div', { className: 'mp-body' }, current.body),

        // 实时日志区：只在有任务时出现，跑完保留结果
        job ? h(JobPanel, { job, onCancel: cancelJob }) : null,

        h('footer', { className: 'mp-foot' },
          h('div', { className: 'mp-row' },
            h('span', { className: 'mp-label' }, '设为默认（写回 config.json）'),
            h('button', {
              type: 'button',
              className: 'mp-switch',
              role: 'switch',
              'aria-checked': String(!!s.saveAsDefault),
              'aria-label': '设为默认',
              onClick: () => patch({ saveAsDefault: !s.saveAsDefault }),
            }),
          ),
          error ? h('div', { className: 'mp-err', role: 'alert' }, error) : null,
          notice ? h('div', { className: 'mp-ok' }, notice) : null,
          // 主操作：自动流水线。每个按钮只显示自己那个任务的状态，
          // 这样点「用手填题材」时不会让「自动出稿」也显示执行中。
          h('div', { className: 'mp-actions' },
            h('button', {
              type: 'button',
              className: 'mp-ghost mp-collectbtn',
              onClick: () => runCollect('propose'),
              disabled: busy,
              title: '按「范围」页签填的方向，让 AI 拟一批题材进池子',
            }, runningKind === 'collect' ? '拟题中…' : '按方向拟题'),
            h('button', {
              type: 'button',
              className: 'mp-primary',
              onClick: runAuto,
              disabled: busy,
              title: '从选题池取一条没用的，全自动跑到草稿箱',
            }, runningKind === 'auto' ? '自动出稿中…' : '自动出稿'),
          ),
          h('div', { className: 'mp-actions' },
            source === 'pool'
              ? h('button', {
                  type: 'button',
                  className: 'mp-ghost',
                  onClick: runPicked,
                  disabled: busy || !picked,
                  title: picked ? '用池子里选中的这条出稿' : '先在「内容」页签的列表里点一条',
                }, runningKind === 'manual' ? '生成中…' : '用选中这条出稿')
              : h('button', {
                  type: 'button',
                  className: 'mp-ghost',
                  onClick: runDirect,
                  disabled: busy || !sanitize(s.topic),
                  title: s.topic ? '用上面填的题材跑一遍' : '先在「内容」页签填题材',
                }, runningKind === 'manual' ? '生成中…' : '用手填题材生成'),
            h('button', { type: 'button', className: 'mp-ghost', onClick: fill, title: '把指令填进对话，由我来跑' }, '填进对话'),
            h('button', { type: 'button', className: 'mp-ghost', onClick: copy }, '复制命令'),
          ),
          h('div', { className: 'mp-note' },
            '「采集选题」从 RSS 补料；「自动出稿」取一条跑完进草稿箱并标记已用。'),
        ),
      )

      return h(React.Fragment, null,
        open ? h('div', { className: 'mp-scrim', onClick: onClose, 'aria-hidden': 'true' }) : null,
        drawer,
      )
    }

    // ---------------------------------------------------------------- 侧边栏入口
    function SidebarEntry(props) {
      const wide = !!(props && props.wide)
      const [open, setOpen] = React.useState(false)
      const close = React.useCallback(() => {
        // 关掉时把焦点退出抽屉：否则它虽然 visibility:hidden，textarea 仍吃键盘输入，
        // 用户以为在跟对话打字，字却进了题材框。
        try {
          const el = document.activeElement
          if (el && typeof el.closest === 'function' && el.closest('.mp-drawer')) el.blur()
        } catch (e) { /* 忽略 */ }
        setOpen(false)
      }, [])

      return h(React.Fragment, null,
        h('button', {
          type: 'button',
          className: 'mp-side',
          'data-rail': String(!wide),
          title: '写公众号',
          'aria-label': '写公众号',
          'aria-expanded': String(open),
          onClick: () => setOpen((v) => !v),
        },
          h(PenIcon),
          wide ? h('span', { className: 'mp-side-label' }, '写公众号') : null,
        ),
        ReactDOM.createPortal(h(PublisherDrawer, { open, onClose: close }), document.body),
      )
    }

    // ---------------------------------------------------------------- 样式
    // 只用 --dsw-alias-* 和 --dsw-specific-* 主题 token，暗色自动跟随
    const CSS = `
.mp-side{display:inline-flex;align-items:center;gap:8px;width:100%;padding:6px 8px;border:none;border-radius:8px;background:transparent;color:var(--dsw-alias-label-secondary);font-size:13px;line-height:20px;font-family:inherit;cursor:pointer;transition:background .15s ease,color .15s ease}
.mp-side:hover{background:var(--dsw-alias-bg-layer-2);color:var(--dsw-alias-label-primary)}
.mp-side[data-rail="true"]{width:auto;justify-content:center;padding:6px}
.mp-side svg{flex:none}
.mp-side-label{white-space:nowrap;overflow:hidden;text-overflow:ellipsis}

.mp-scrim{position:fixed;inset:0;z-index:880;background:transparent}
.mp-drawer{position:fixed;top:0;right:0;bottom:0;z-index:890;width:var(--mp-w,420px);max-width:calc(100vw - 16px);display:flex;flex-direction:column;background:var(--dsw-alias-bg-layer-1);color:var(--dsw-alias-label-primary);border-left:1px solid var(--dsw-alias-border-l1);box-shadow:-16px 0 44px rgba(0,0,0,.14);font-size:13px;line-height:1.55;transform:translateX(102%);visibility:hidden;pointer-events:none;transition:transform .22s cubic-bezier(.32,.72,0,1),visibility 0s linear .22s}
.mp-drawer[data-open="true"]{transform:none;visibility:visible;pointer-events:auto;transition:transform .22s cubic-bezier(.32,.72,0,1),visibility 0s linear 0s}

.mp-grip{position:absolute;left:-3px;top:0;bottom:0;width:7px;cursor:col-resize;z-index:2}
.mp-grip:hover{background:var(--dsw-alias-border-l2);opacity:.6}
/* 常驻收起把手：竖排贴在左边缘中部，任何滚动位置都在 */
.mp-collapse{position:absolute;left:-34px;top:50%;transform:translateY(-50%);width:34px;height:96px;display:flex;flex-direction:column;align-items:center;justify-content:center;gap:2px;padding:0;cursor:pointer;z-index:3;background:var(--dsw-alias-bg-layer-1);color:var(--dsw-alias-label-secondary);border:1px solid var(--dsw-alias-border-l1);border-right:none;border-radius:10px 0 0 10px;box-shadow:-6px 3px 16px rgba(0,0,0,.07);transition:background .15s ease,color .15s ease}
.mp-collapse:hover{background:var(--dsw-alias-bg-layer-2);color:var(--dsw-alias-label-primary)}
.mp-collapse:focus-visible{outline:2px solid var(--dsw-alias-brand-primary);outline-offset:1px}
.mp-collapseicon{font-size:17px;line-height:1}
.mp-collapsetext{font-size:10px;line-height:1;letter-spacing:.08em;writing-mode:vertical-rl}

/* 顶部留 42px：抽屉是 fixed top:0，右上角会和窗口自己的「— □ ✕」重叠，
   × 会被压住点不到，误点还可能把整个 DSH 关掉。 */
.mp-head{display:flex;align-items:flex-start;gap:10px;padding:42px 14px 8px 18px}
.mp-headtext{flex:1;min-width:0}
.mp-title{font-size:15px;font-weight:600;letter-spacing:.01em}
.mp-sub{font-size:11.5px;color:var(--dsw-alias-label-secondary);margin-top:2px}
.mp-iconbtn{flex:none;display:flex;align-items:center;justify-content:center;width:28px;height:28px;border:1px solid var(--dsw-alias-border-l1);border-radius:8px;background:var(--dsw-alias-bg-layer-2);color:var(--dsw-alias-label-secondary);font-size:17px;line-height:1;cursor:pointer;transition:background .15s ease,color .15s ease,border-color .15s ease}
.mp-iconbtn:hover{background:var(--dsw-alias-bg-layer-2);color:var(--dsw-alias-label-primary)}

.mp-tabs{display:flex;gap:2px;padding:2px 12px 8px 14px;overflow-x:auto;scrollbar-width:none}
.mp-tabs::-webkit-scrollbar{display:none}
.mp-tab{flex:none;border:none;background:transparent;color:var(--dsw-alias-label-secondary);padding:5px 11px;border-radius:999px;font-size:12.5px;font-family:inherit;cursor:pointer;transition:background .15s ease,color .15s ease}
.mp-tab:hover{background:var(--dsw-alias-bg-layer-2)}
.mp-tab[data-active="true"]{background:var(--dsw-alias-bg-layer-2);color:var(--dsw-alias-label-primary);font-weight:600}

.mp-body{flex:1;min-height:0;overflow-y:auto;padding:6px 18px 18px;display:flex;flex-direction:column;gap:15px}
.mp-field{display:flex;flex-direction:column;gap:6px}
.mp-row{display:flex;align-items:center;justify-content:space-between;gap:10px}
.mp-labelrow{display:flex;align-items:baseline;justify-content:space-between;gap:8px}
.mp-label{font-size:12px;color:var(--dsw-alias-label-secondary)}
.mp-value{font-size:12px;font-variant-numeric:tabular-nums;color:var(--dsw-alias-label-primary)}
.mp-note{font-size:11.5px;color:var(--dsw-alias-label-secondary);line-height:1.45}

.mp-input,.mp-textarea{width:100%;box-sizing:border-box;padding:7px 10px;border-radius:8px;border:1px solid var(--dsw-alias-border-l1);background:var(--dsw-alias-bg-base);color:var(--dsw-alias-label-primary);font-size:13px;line-height:1.5;font-family:inherit;outline:none;transition:border-color .15s ease,box-shadow .15s ease}
.mp-textarea{resize:vertical;min-height:44px}
.mp-input:focus,.mp-textarea:focus{border-color:var(--dsw-alias-brand-primary);box-shadow:0 0 0 1px var(--dsw-alias-brand-primary)}
.mp-hex{max-width:104px;font-family:ui-monospace,Consolas,monospace;font-size:12px}

.mp-range{width:100%;height:18px;margin:0;background:transparent;cursor:pointer;accent-color:var(--dsw-alias-brand-primary)}
.mp-range::-webkit-slider-runnable-track{height:4px;border-radius:999px;background:var(--dsw-alias-border-l2)}
.mp-range::-webkit-slider-thumb{-webkit-appearance:none;appearance:none;width:14px;height:14px;margin-top:-5px;border-radius:50%;background:var(--dsw-alias-brand-primary);border:2px solid var(--dsw-alias-bg-layer-1);box-shadow:0 1px 3px rgba(0,0,0,.2)}
.mp-range::-moz-range-track{height:4px;border-radius:999px;background:var(--dsw-alias-border-l2)}
.mp-range::-moz-range-thumb{width:12px;height:12px;border-radius:50%;background:var(--dsw-alias-brand-primary);border:2px solid var(--dsw-alias-bg-layer-1)}

.mp-seg{display:inline-flex;padding:2px;gap:2px;background:var(--dsw-alias-bg-layer-2);border-radius:9px;align-self:flex-start;max-width:100%;overflow-x:auto;scrollbar-width:none}
.mp-seg::-webkit-scrollbar{display:none}
.mp-seg button{flex:none;border:none;background:transparent;color:var(--dsw-alias-label-secondary);font-size:12.5px;font-family:inherit;padding:4px 11px;border-radius:7px;cursor:pointer;transition:background .15s ease,color .15s ease}
.mp-seg button[data-active="true"]{background:var(--dsw-alias-bg-layer-1);color:var(--dsw-alias-label-primary);font-weight:600;box-shadow:0 1px 2px rgba(0,0,0,.10)}

.mp-switch{position:relative;flex:none;width:36px;height:20px;border:none;border-radius:999px;background:var(--dsw-alias-border-l2);cursor:pointer;transition:background .18s ease;padding:0}
.mp-switch[aria-checked="true"]{background:var(--dsw-alias-brand-primary)}
.mp-switch::after{content:"";position:absolute;top:2px;left:2px;width:16px;height:16px;border-radius:50%;background:var(--dsw-alias-bg-layer-1);box-shadow:0 1px 2px rgba(0,0,0,.25);transition:transform .18s cubic-bezier(.32,.72,0,1)}
.mp-switch[aria-checked="true"]::after{transform:translateX(16px)}

.mp-chips{display:flex;gap:6px;flex-wrap:wrap}
.mp-chip{border:1px solid var(--dsw-alias-border-l1);background:var(--dsw-alias-bg-base);color:var(--dsw-alias-label-secondary);border-radius:999px;padding:4px 12px;font-size:12.5px;font-family:inherit;cursor:pointer;transition:border-color .15s ease,color .15s ease}
.mp-chip[data-active="true"]{border-color:var(--dsw-alias-brand-primary);color:var(--dsw-alias-brand-primary);font-weight:600}
.mp-chip:disabled{cursor:default}

.mp-swatches{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.mp-swatch{width:22px;height:22px;border-radius:7px;border:1px solid var(--dsw-alias-border-l2);cursor:pointer;padding:0;transition:transform .12s ease}
.mp-swatch:hover{transform:scale(1.08)}
.mp-swatch[data-active="true"]{box-shadow:0 0 0 2px var(--dsw-alias-bg-layer-1),0 0 0 4px var(--dsw-alias-brand-primary)}

.mp-foot{flex:none;border-top:1px solid var(--dsw-alias-border-l1);background:var(--dsw-alias-bg-layer-1);padding:10px 18px 14px;display:flex;flex-direction:column;gap:8px}
.mp-actions{display:flex;gap:8px;align-items:center}
.mp-primary{flex:1;padding:8px 14px;border:none;border-radius:9px;background:var(--dsw-alias-brand-primary);color:var(--dsw-alias-bg-base);font-size:13px;font-weight:600;font-family:inherit;cursor:pointer;transition:opacity .15s ease}
.mp-primary:hover{opacity:.9}
.mp-ghost{flex:none;padding:8px 12px;border-radius:9px;border:1px solid var(--dsw-alias-border-l1);background:transparent;color:var(--dsw-alias-label-secondary);font-size:12.5px;font-family:inherit;cursor:pointer;transition:background .15s ease,color .15s ease}
.mp-ghost:hover{background:var(--dsw-alias-bg-layer-2);color:var(--dsw-alias-label-primary)}
.mp-preview-toggle{align-self:flex-start;border:none;background:transparent;color:var(--dsw-alias-label-secondary);font-size:11.5px;font-family:inherit;padding:0;cursor:pointer;text-decoration:underline;text-underline-offset:2px}
.mp-preview{margin:0;padding:10px;max-height:150px;overflow:auto;border:1px solid var(--dsw-alias-border-l1);border-radius:8px;background:var(--dsw-alias-bg-layer-2);color:var(--dsw-alias-label-secondary);font-family:ui-monospace,Consolas,monospace;font-size:11px;line-height:1.6;white-space:pre-wrap;word-break:break-all}
.mp-err{font-size:11.5px;color:var(--dsw-alias-state-error-primary)}
.mp-ok{font-size:11.5px;color:var(--dsw-alias-state-success-primary)}

.mp-job{flex:none;border-top:1px solid var(--dsw-alias-border-l1);background:var(--dsw-alias-bg-layer-2);padding:8px 18px;display:flex;flex-direction:column;gap:6px;max-height:250px;overflow:auto}
.mp-jobhead{display:flex;align-items:center;gap:8px}
.mp-jobstate{font-size:12px;font-weight:600;color:var(--dsw-alias-label-primary)}
.mp-job[data-state="failed"] .mp-jobstate{color:var(--dsw-alias-state-error-primary)}
.mp-job[data-state="done"] .mp-jobstate{color:var(--dsw-alias-state-success-primary)}
.mp-job[data-state="running"] .mp-jobstate,.mp-job[data-state="retrying"] .mp-jobstate{color:var(--dsw-alias-brand-primary)}
.mp-jobid{font-size:10.5px;color:var(--dsw-alias-label-secondary);font-family:ui-monospace,Consolas,monospace}
.mp-jobkind{font-size:10.5px;color:var(--dsw-alias-label-secondary);border:1px solid var(--dsw-alias-border-l1);border-radius:999px;padding:1px 7px}
.mp-jobcancel{margin-left:6px;border:1px solid var(--dsw-alias-border-l1);background:transparent;color:var(--dsw-alias-label-secondary);border-radius:6px;padding:2px 10px;font-size:11.5px;font-family:inherit;cursor:pointer}
.mp-logtoggle{margin-left:auto;border:1px solid var(--dsw-alias-border-l1);background:transparent;color:var(--dsw-alias-label-secondary);border-radius:6px;padding:2px 8px;font-size:11px;font-family:inherit;cursor:pointer;white-space:nowrap}
.mp-logtoggle:hover{background:var(--dsw-alias-bg-layer-1);color:var(--dsw-alias-label-primary)}
.mp-logtoggle[data-open="1"]{color:var(--dsw-alias-label-primary);border-color:var(--dsw-alias-border-l2)}
.mp-joblastline{font-family:ui-monospace,Consolas,monospace;font-size:10.5px;line-height:1.5;color:var(--dsw-alias-label-secondary);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;padding:2px 8px;border-radius:6px;background:var(--dsw-alias-bg-base);border:1px solid var(--dsw-alias-border-l1)}
.mp-jobcancel:hover{background:var(--dsw-alias-bg-layer-1);color:var(--dsw-alias-label-primary)}
.mp-jobresult{display:flex;flex-direction:column;gap:3px;padding:6px 8px;border-radius:7px;background:var(--dsw-alias-bg-layer-1);border:1px solid var(--dsw-alias-border-l1)}
.mp-kv{display:flex;justify-content:space-between;gap:10px;font-size:11.5px;color:var(--dsw-alias-label-secondary)}
.mp-kv b{color:var(--dsw-alias-label-primary);font-weight:600;text-align:right;word-break:break-all}
.mp-kv code{font-family:ui-monospace,Consolas,monospace;font-size:10.5px;color:var(--dsw-alias-label-primary)}
.mp-jobtip{font-size:10.5px;color:var(--dsw-alias-label-secondary);margin-top:2px}
.mp-joberr{margin:0;padding:6px 8px;border-radius:7px;background:var(--dsw-alias-bg-layer-1);border:1px solid var(--dsw-alias-state-error-primary);color:var(--dsw-alias-state-error-primary);font-family:ui-monospace,Consolas,monospace;font-size:10.5px;line-height:1.5;white-space:pre-wrap;max-height:110px;overflow:auto}
.mp-joblog{margin:0;padding:6px 8px;border-radius:7px;background:var(--dsw-alias-bg-base);border:1px solid var(--dsw-alias-border-l1);color:var(--dsw-alias-label-secondary);font-family:ui-monospace,Consolas,monospace;font-size:10.5px;line-height:1.55;white-space:pre-wrap;word-break:break-all;max-height:140px;overflow:auto}
.mp-poollink{border:none;background:transparent;color:var(--dsw-alias-brand-primary);font-size:11.5px;font-family:inherit;padding:0;cursor:pointer;text-decoration:underline;text-underline-offset:2px}
.mp-job[data-state="empty"] .mp-jobstate{color:var(--dsw-alias-state-warn-primary)}
.mp-job[data-state="no_direction"] .mp-jobstate{color:var(--dsw-alias-state-warn-primary)}
.mp-proposed{display:flex;flex-direction:column;gap:3px;margin-top:2px;padding-top:4px;border-top:1px dashed var(--dsw-alias-border-l1)}
.mp-proposeditem{font-size:11px;color:var(--dsw-alias-label-primary);line-height:1.45}
.mp-collectbtn{flex:none}
.mp-jobempty{padding:6px 8px;border-radius:7px;background:var(--dsw-alias-bg-layer-1);border:1px solid var(--dsw-alias-state-warn-primary);font-size:11.5px;color:var(--dsw-alias-label-primary);display:flex;flex-direction:column;gap:4px}
/* ------------------------------------------------------------ 选题池 */
.mp-poollist{display:flex;flex-direction:column;gap:2px;max-height:216px;overflow:auto;padding:2px;border:1px solid var(--dsw-alias-border-l1);border-radius:9px;background:var(--dsw-alias-bg-base)}
.mp-poolrow{display:flex;align-items:stretch;gap:2px;border-radius:7px}
.mp-poolrow:hover{background:var(--dsw-alias-bg-layer-1)}
.mp-poolrow[data-picked="true"]{background:var(--dsw-alias-bg-layer-2);box-shadow:inset 0 0 0 1px var(--dsw-alias-brand-primary)}
.mp-poolpick{flex:1;min-width:0;display:flex;align-items:baseline;gap:7px;padding:6px 8px;border:none;background:transparent;font-family:inherit;font-size:12.5px;color:var(--dsw-alias-label-primary);text-align:left;cursor:pointer;border-radius:7px}
.mp-poolid{flex:none;font-size:10.5px;font-variant-numeric:tabular-nums;color:var(--dsw-alias-label-secondary);opacity:.85}
.mp-pooltitle{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;line-height:1.5}
.mp-poolrow[data-used="true"] .mp-pooltitle{color:var(--dsw-alias-label-secondary);text-decoration:line-through;text-decoration-thickness:1px}
.mp-poolrow[data-used="true"] .mp-poolid::after{content:" ✓";color:var(--dsw-alias-state-success-primary)}
.mp-pooldel{flex:none;width:26px;border:none;background:transparent;color:var(--dsw-alias-label-secondary);font-size:12px;font-family:inherit;cursor:pointer;border-radius:7px;opacity:0;transition:opacity .12s ease,color .12s ease,background .12s ease}
.mp-poolrow:hover .mp-pooldel,.mp-pooldel:focus-visible{opacity:1}
.mp-pooldel:hover{color:var(--dsw-alias-state-error-primary);background:var(--dsw-alias-bg-overlay)}
.mp-poolcount{font-size:11px;color:var(--dsw-alias-label-secondary);font-variant-numeric:tabular-nums}
.mp-poolempty{padding:9px 10px;border-radius:8px;border:1px dashed var(--dsw-alias-border-l2);background:var(--dsw-alias-bg-base);font-size:11.5px;line-height:1.55;color:var(--dsw-alias-label-secondary)}
.mp-pooladd{display:flex;align-items:center;gap:6px;margin-top:2px}
.mp-pooladd .mp-input{flex:1;min-width:0}
.mp-pooladdbtn{flex:none;white-space:nowrap}
.mp-pickedbox{padding:7px 10px;border-radius:8px;border:1px solid var(--dsw-alias-border-l1);background:var(--dsw-alias-bg-layer-1);font-size:12.5px;line-height:1.55;color:var(--dsw-alias-label-primary);word-break:break-word}
`

    // ---------------------------------------------------------------- 导出
    return {
      inject: ['slots'],
      apply(ctx) {
        // CSS：直接塞 <style> 标签（不依赖 styles builtin，静态 bundle 下更稳）
        try {
          const s = document.createElement('style')
          s.id = 'mp-publisher-css'
          s.textContent = CSS
          document.head && document.head.appendChild(s)
        } catch (e) {
          // 样式注入失败不阻断入口注册
        }

        // 侧边栏入口（root 作用域）：Settings 旁的「写公众号」按钮。
        // 官方模板写法：inject 直接调用、不包 ctx.effect——effect 会把回调延迟到
        // 挂载之后，槽位投影在此之前已完成，注册会落空。
        ctx.slots.inject('sidebar.footer.action', () =>
          ctx.slots.register(
            { name: 'sidebar.footer.action', id: 'mp-publisher', order: 20, label: () => '写公众号' },
            SidebarEntry,
          ),
        )

        // 输入框桥（session 作用域）：渲染 null，只把 inputActions 存到模块级桥上
        ctx.slots.inject('conversation.composer.dock', () =>
          ctx.slots.register(
            { name: 'conversation.composer.dock', id: 'mp-publisher-bridge', order: 99 },
            ComposerBridge,
          ),
        )
      },
    }
  },
})
