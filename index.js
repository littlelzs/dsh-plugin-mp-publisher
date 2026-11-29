/**
 * Host 侧：真正的执行端
 *
 * 这版把「点按钮 → 填输入框 → Agent 读命令 → Agent 跑脚本」改成
 * 「点按钮 → Client fetch → Host 起 python 子进程 → 流式回传日志」。
 *
 * 为什么这样改：
 *   旧路线每篇文章都要过一轮对话，Agent 会做判断、会跑偏、还烧 token。
 *   新路线点一下就直连脚本，产物和日志直接回界面，不经过模型。
 *
 * 暴露的 HTTP 路由（都在 /mp-publisher 前缀下，鉴权 required）：
 *   POST /mp-publisher/run        起一次任务，返回 jobId
 *   GET  /mp-publisher/jobs       列出所有任务（含状态、日志、结果）
 *   POST /mp-publisher/cancel     取消某个任务
 *   GET  /mp-publisher/config     读 config.json 当前值（抽屉初始化用）
 *   POST /mp-publisher/config     写回 config.json（「设为默认」用）
 *   GET  /mp-publisher/topics     读选题池（「用选题池」模式用）
 *
 * 设计取舍：
 *   · 用轮询而不是 SSE/WebSocket：DSH 的 webServer 路由是普通 HTTP handler，
 *     轮询实现最简单、断线自恢复，日志量本来就不大（一篇几千行）。
 *   · 子进程用 node:child_process 而不是 ctx.subprocess：后者是抽象服务，
 *     拿它要处理 provider 语义；这里只是本机跑 python，直接 spawn 更直接。
 *   · 任务状态存内存 + 落盘日志文件，重启后仍能看历史日志。
 */

import { spawn } from 'node:child_process'
import { existsSync, mkdirSync, readFileSync, writeFileSync, renameSync, createWriteStream } from 'node:fs'
import { join, resolve as resolvePath, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = dirname(fileURLToPath(import.meta.url))

// 项目根目录：默认取本文件所在目录（插件装在哪，项目就在哪）。
// 想指向别处就设环境变量 MP_PUBLISHER_HOME，不要改这行源码。
const PROJECT = process.env.MP_PUBLISHER_HOME
  ? resolvePath(process.env.MP_PUBLISHER_HOME)
  : resolvePath(__dirname)
const OUT_DIR = join(PROJECT, 'out')
const JOB_LOG_DIR = join(OUT_DIR, 'plugin-jobs')
const CONFIG_PATH = join(PROJECT, 'config.json')
const TOPICS_PATH = join(PROJECT, 'topics.json')
const PYTHON = 'python'

// 内存里的任务表。jobId → job
const jobs = new Map()
let seq = 0

function nowIso() {
  return new Date().toISOString()
}

function newJobId() {
  seq += 1
  return `mp-${Date.now()}-${seq}`
}

function ensureDirs() {
  try { mkdirSync(JOB_LOG_DIR, { recursive: true }) } catch (e) { /* 目录已存在 */ }
}

/**
 * 把参数对象拼成 publish.py 的完整 argv。
 *
 * 「本次覆盖」的语义：所有可调项都以 --set / --add 传过去，不碰 config.json。
 * 这样抽屉里的调整只影响这一次；要落盘另走 save 分支。
 */
function buildPublishArgv(p) {
  const argv = ['scripts/publish.py']

  const topic = String(p.topic || '').trim()
  const angle = String(p.angle || '').trim()
  if (topic) argv.push('--topic', topic)
  if (angle) argv.push('--angle', angle)

  const words = Number(p.words) || 1200
  argv.push('--words', String(words))
  argv.push('--style', p.style === 'casual' ? 'casual' : 'mixed')

  const theme = p.theme || 'grace'
  const color = p.color || '#1a6d3c'
  argv.push('--theme', theme, '--color', color)

  if (p.aiCover === false) argv.push('--no-ai-cover')
  const stopAt = p.stopAt || 'draft'
  if (stopAt !== 'draft') argv.push('--stop-at', stopAt)
  if (p.dryRun) argv.push('--dry-run')

  // 标量覆盖
  const sets = [
    ['写作.温度', String(p.temperature ?? 0.8)],
    ['写作.文风', p.style === 'casual' ? 'casual' : 'mixed'],
    ['写作.最多重写轮次', String(p.rewriteRounds ?? 4)],
    ['降AI味.启用', p.humanize === false ? 'false' : 'true'],
    ['质检.最少字数', String(p.minWords ?? 500)],
    ['排版.主题', theme],
    ['排版.主色', color],
    ['封面.启用AI配图', p.aiCover === false ? 'false' : 'true'],
    ['封面.采样步数', String(p.steps ?? 4)],
    ['封面.CFG', String(p.cfgScale ?? 1.5)],
    ['封面.遮罩深度', String(p.maskDepth ?? 232)],
  ]
  const author = String(p.author || '').trim()
  if (author) sets.push(['微信.作者名', author])
  for (const [k, v] of sets) argv.push('--set', `${k}=${v}`)

  // 列表追加
  if (p.humanize !== false) {
    const tol = Array.isArray(p.tolerance) && p.tolerance.length ? p.tolerance : ['干净']
    for (const v of tol) argv.push('--add', `降AI味.容忍等级=${v}`)
  }

  return argv
}

/** 「设为默认」：把这些值写回 config.json，走 set_config.py（它自带备份和自检） */
function buildSaveArgv(p) {  const argv = ['scripts/set_config.py']
  const sets = [
    ['写作.温度', String(p.temperature ?? 0.8)],
    ['写作.文风', p.style === 'casual' ? 'casual' : 'mixed'],
    ['写作.最多重写轮次', String(p.rewriteRounds ?? 4)],
    ['降AI味.启用', p.humanize === false ? 'false' : 'true'],
    ['质检.最少字数', String(p.minWords ?? 500)],
    ['排版.主题', p.theme || 'grace'],
    ['排版.主色', p.color || '#1a6d3c'],
    ['封面.启用AI配图', p.aiCover === false ? 'false' : 'true'],
    ['封面.采样步数', String(p.steps ?? 4)],
    ['封面.CFG', String(p.cfgScale ?? 1.5)],
    ['封面.遮罩深度', String(p.maskDepth ?? 232)],
  ]
  for (const [k, v] of sets) argv.push('--set', `${k}=${v}`)
  return argv
}

/**
 * 起一个子进程任务。
 *
 * 为什么要「自动重试一次」：LLM 偶发抽风、ComfyUI 刚启动还没 ready，
 * 这类错误重试一次基本能过。真错（比如题材为空）不重试，直接报。
 */
function startJob(kind, argv, meta, retryLeft) {
  ensureDirs()
  const id = newJobId()
  const logPath = join(JOB_LOG_DIR, `${id}.log`)
  const job = {
    id,
    kind,
    meta,
    state: 'running',
    startedAt: nowIso(),
    endedAt: null,
    exitCode: null,
    logPath,
    log: '',
    result: null,
    error: null,
    retryLeft: retryLeft ?? 0,
  }
  jobs.set(id, job)

  const stream = createWriteStream(logPath, { flags: 'a' })
  const child = spawn(PYTHON, argv, {
    cwd: PROJECT,
    windowsHide: true,
    env: { ...process.env, PYTHONIOENCODING: 'utf-8', PYTHONUTF8: '1' },
  })

  job.pid = child.pid

  const push = (text) => {
    // 只保留尾部 200 KB，防止长任务把内存吃满
    job.log += text
    if (job.log.length > 200 * 1024) job.log = job.log.slice(-200 * 1024)
    stream.write(text)
  }

  child.stdout.setEncoding('utf8')
  child.stderr.setEncoding('utf8')
  child.stdout.on('data', push)
  child.stderr.on('data', push)

  child.on('error', (e) => {
    job.state = 'failed'
    job.error = `启动失败：${e.message}`
    job.endedAt = nowIso()
    push(`\n[插件] ${job.error}\n`)
    try { stream.end() } catch (e2) {}
  })

  child.on('exit', (code) => {
    job.exitCode = code
    job.endedAt = nowIso()

    if (code === 0) {
      job.state = 'done'
      job.result = extractResult(job.log)
      // 从池子里手选的那条：真进了草稿箱才标记已用（规则与 auto_publish 一致，
      // 只跑到 render / dry-run 都不动标记，免得调试几次把题材吃光）
      if (job.meta && job.meta.topicId && job.result && job.result.media_id) {
        try {
          markTopicUsed(job.meta.topicId, {
            draft_title: job.result.title,
            draft_media_id: job.result.media_id,
          })
          push(`\n[插件] 已把 ${job.meta.topicId} 标记为已用\n`)
        } catch (e) {
          push(`\n[插件] 标记已用失败：${e.message}\n`)
        }
      }
    } else if (code === 2 && /"reason"\s*:\s*"empty_pool"/.test(job.log)) {
      // 选题池空了。这是正常业务状态，不是故障：
      // 不重试（重试还是空）、不标红报错，前端提示「去补料」。
      job.state = 'empty'
      job.result = extractResult(job.log)
      job.error = '选题池没有待用的题材了，先补料再点自动'
    } else if (code === 2 && /"reason"\s*:\s*"no_direction"/.test(job.log)) {
      // 拟题时还没填「账号方向」。同样不是故障，提示去填。
      job.state = 'no_direction'
      job.result = extractResult(job.log)
      job.error = '还没填「账号方向」：切到「范围」页签，写一句这个号写什么'
    } else {
      // 判断该不该重试：题材为空这种错误重试也没用
      const retriable = job.retryLeft > 0 && !/需要 --topic 或 --md|缺 topic|empty_pool|no_direction/.test(job.log)
      if (retriable) {
        job.state = 'retrying'
        push(`\n[插件] 退出码 ${code}，自动重试一次…\n`)
        const next = startJob(kind, argv, { ...meta, retryOf: id }, job.retryLeft - 1)
        job.retryOf = next.id
      } else {
        job.state = 'failed'
        job.error = lastErrorLines(job.log)
      }
    }
    try { stream.end() } catch (e) {}
  })

  return job
}

/** 从脚本的 JSON 输出里抽关键字段。它在最后一次性打印。 */
function extractResult(log) {
  const out = {}
  const grab = (label, re) => {
    const m = log.match(re)
    if (m) out[label] = m[1]
  }
  grab('title', /"title"\s*:\s*"([^"]+)"/)
  grab('media_id', /"media_id"\s*:\s*"([^"]+)"/)
  grab('ai_taste', /"ai_taste"\s*:\s*"([^"]+)"/)
  grab('chars', /"chars"\s*:\s*(\d+)/)
  grab('message', /"message"\s*:\s*"([^"]+)"/)
  const ok = /"ok"\s*:\s*true/.test(log)
  out.ok = ok
  if (out.chars) out.chars = Number(out.chars)

  // 自动模式会带一段 auto 信息，把「这条是从哪来的」也显示出来
  if (/"auto"\s*:\s*\{/.test(log)) {
    out.auto = {}
    const pick = (label, re) => {
      const m = log.match(re)
      if (m) out.auto[label] = m[1]
    }
    pick('topic_id', /"topic_id"\s*:\s*"([^"]+)"/)
    pick('topic', /"auto"\s*:\s*\{[^}]*?"topic"\s*:\s*"([^"]*)"/)
    pick('marked_used', /"marked_used"\s*:\s*(true|false)/)
    pick('pool_pending_after', /"pool_pending_after"\s*:\s*(\d+)/)
  }

  if (/"reason"\s*:\s*"empty_pool"/.test(log)) out.reason = 'empty_pool'
  if (/"reason"\s*:\s*"no_direction"/.test(log)) out.reason = 'no_direction'

  // 补料任务（拟题 / RSS 采集）：把「加了几条」「池子现在多少」带出来
  if (/"candidates_found"\s*:/.test(log) || /"would_add"\s*:/.test(log) || /"added"\s*:\s*\[/.test(log)) {
    const num = (label, re) => {
      const m = log.match(re)
      if (m) out[label] = Number(m[1])
    }
    num('candidates_found', /"candidates_found"\s*:\s*(\d+)/)
    num('would_add', /"would_add"\s*:\s*(\d+)/)
    num('pool_total', /"pool_total"\s*:\s*(\d+)/)
    num('pool_pending', /"pool_pending"\s*:\s*(\d+)/)

    // 拟题模式：数 added 数组里有几个 id
    const addedIds = log.match(/"id"\s*:\s*"t\d+"/g)
    if (addedIds) out.added_count = addedIds.length

    // 拟出来的题目本身也带出来，界面直接显示标题
    const topicHits = [...log.matchAll(/"topic"\s*:\s*"([^"]{2,80})"/g)].map((m) => m[1])
    if (topicHits.length) out.proposed = topicHits.slice(0, 8)

    out.kind = 'collect'

    // 范围过滤情况：让用户知道「拦掉了什么、为什么」
    if (/"scope"\s*:\s*\{/.test(log)) {
      const m = log.match(/"scope"\s*:\s*\{[\s\S]*?\n\s*\}/)
      if (m && /"enabled"\s*:\s*true/.test(m[0])) {
        out.scopeEnabled = true
        const d = m[0].match(/"direction"\s*:\s*"([^"]*)"/)
        if (d) out.scopeDirection = d[1]
        const dm = m[0].match(/"dropped"\s*:\s*\[/)
        if (dm) out.scopeDropped = (m[0].match(/"reason"/g) || []).length
      } else {
        out.scopeEnabled = false
      }
    }
  }

  return Object.keys(out).length > 1 ? out : null
}

function lastErrorLines(log) {
  const lines = log.split(/\r?\n/).filter(Boolean)
  const tail = lines.slice(-20).join('\n')
  return tail || '未知错误（无输出）'
}

function jobView(job, includeLog) {
  const v = {
    id: job.id,
    kind: job.kind,
    state: job.state,
    startedAt: job.startedAt,
    endedAt: job.endedAt,
    exitCode: job.exitCode,
    result: job.result,
    error: job.error,
    retryOf: job.retryOf || null,
    pid: job.pid || null,
  }
  if (includeLog) v.log = job.log
  return v
}

function json(res, code, obj) {
  const body = JSON.stringify(obj)
  res.writeHead(code, {
    'content-type': 'application/json; charset=utf-8',
    'cache-control': 'no-store',
  })
  res.end(body)
}

function readBody(req, limitBytes = 512 * 1024) {
  return new Promise((resolve, reject) => {
    let size = 0
    const chunks = []
    req.on('data', (c) => {
      size += c.length
      if (size > limitBytes) { reject(new Error('请求体过大')); req.destroy(); return }
      chunks.push(c)
    })
    req.on('end', () => {
      const text = Buffer.concat(chunks).toString('utf8')
      if (!text.trim()) return resolve({})
      try { resolve(JSON.parse(text)) } catch (e) { reject(new Error('JSON 解析失败')) }
    })
    req.on('error', reject)
  })
}

/** 浅合并写入 config.json，保留 __说明 注释键和分组结构 */
function saveDefaults(patch) {
  const raw = JSON.parse(readFileSync(CONFIG_PATH, 'utf8'))
  const put = (group, key, value) => {
    if (!raw[group]) raw[group] = {}
    raw[group][key] = value
  }
  if (patch.temperature !== undefined) put('写作', '温度', Number(patch.temperature))
  if (patch.style !== undefined) put('写作', '文风', patch.style === 'casual' ? 'casual' : 'mixed')
  if (patch.rewriteRounds !== undefined) put('写作', '最多重写轮次', Number(patch.rewriteRounds))
  if (patch.words !== undefined) put('写作', '字数', Number(patch.words))
  if (patch.humanize !== undefined) put('降AI味', '启用', !!patch.humanize)
  if (patch.tolerance !== undefined && Array.isArray(patch.tolerance)) put('降AI味', '容忍等级', patch.tolerance)
  if (patch.minWords !== undefined) put('质检', '最少字数', Number(patch.minWords))
  if (patch.theme !== undefined) put('排版', '主题', patch.theme)
  if (patch.color !== undefined) put('排版', '主色', patch.color)
  if (patch.aiCover !== undefined) put('封面', '启用AI配图', !!patch.aiCover)
  if (patch.steps !== undefined) put('封面', '采样步数', Number(patch.steps))
  if (patch.cfgScale !== undefined) put('封面', 'CFG', Number(patch.cfgScale))
  if (patch.maskDepth !== undefined) put('封面', '遮罩深度', Number(patch.maskDepth))
  if (patch.author !== undefined) put('微信', '作者名', String(patch.author))

  const text = JSON.stringify(raw, null, 2) + '\n'
  JSON.parse(text) // 自检
  writeFileSync(CONFIG_PATH, text, 'utf8')
  return true
}

// ---------------------------------------------------------------- 选题池读写
// 池子只有 topics.json 一个来源，python 侧（auto_publish/propose_topics）也用同一个文件，
// 所以这里写盘必须是「备份 + 临时文件 + 原子改名」，避免半截文件把池子写坏。
function readTopics() {
  const raw = JSON.parse(readFileSync(TOPICS_PATH, 'utf8'))
  return Array.isArray(raw) ? raw : (raw.topics || raw.items || [])
}

function writeTopics(list) {
  const text = JSON.stringify(list, null, 2) + '\n'
  JSON.parse(text) // 自检
  try {
    if (existsSync(TOPICS_PATH)) writeFileSync(`${TOPICS_PATH}.bak`, readFileSync(TOPICS_PATH))
  } catch (e) { /* 备份失败不阻断 */ }
  const tmp = `${TOPICS_PATH}.tmp`
  writeFileSync(tmp, text, 'utf8')
  renameSync(tmp, TOPICS_PATH)
}

function topicTitle(item) {
  return String(item.topic || item.title || item.标题 || item.题材 || '').trim()
}

function nextTopicId(list) {
  let n = 0
  for (const t of list) {
    const m = /^t(\d+)$/.exec(String(t.id || ''))
    if (m) n = Math.max(n, Number(m[1]))
  }
  return `t${String(n + 1).padStart(3, '0')}`
}

function topicSummary(list) {
  const pending = list.filter((t) => !t.used && !t.已用)
  return { total: list.length, fresh: pending.length, topics: pending }
}

function addTopic(p) {
  const title = String(p.topic || '').trim()
  if (!title) throw new Error('题材不能为空')
  const list = readTopics()
  if (list.some((t) => topicTitle(t) === title)) throw new Error('池子里已经有这一条了')
  const item = {
    id: nextTopicId(list),
    topic: title.slice(0, 200),
    angle: String(p.angle || '').trim().slice(0, 200),
    used: false,
    added_at: nowIso(),
    origin: 'manual',
  }
  list.push(item)
  writeTopics(list)
  return item
}

function removeTopic(id) {
  const list = readTopics()
  const i = list.findIndex((t) => String(t.id) === String(id))
  if (i < 0) throw new Error('池子里没有 id=' + id)
  const [gone] = list.splice(i, 1)
  writeTopics(list)
  return gone
}

function markTopicUsed(id, extra) {
  const list = readTopics()
  const item = list.find((t) => String(t.id) === String(id))
  if (!item) throw new Error('池子里没有 id=' + id)
  item.used = true
  item.used_at = nowIso()
  if (extra && extra.draft_title) item.draft_title = String(extra.draft_title).slice(0, 200)
  if (extra && extra.draft_media_id) item.draft_media_id = String(extra.draft_media_id)
  writeTopics(list)
  return item
}

export function apply(ctx) {
  ctx.inject(['webServer'], (sub) => {
    const ws = (sub && sub.webServer) || (typeof sub.get === 'function' ? sub.get('webServer') : undefined)
    if (!ws) return

    const disposers = []

    // ---- 选题范围：读 / 写 config.json 的「选题范围」组 ----
    // 为什么单独一条：范围是「这个号写什么方向」的业务设定，
    // 和一般参数（字数/温度）不同，用户需要经常调整它来矫正选题质量。
    disposers.push(ws.register({
      kind: 'prefix',
      path: '/mp-publisher/scope',
      auth: 'required',
      handler: async (req, res) => {
        if (req.method === 'GET') {
          try {
            const raw = JSON.parse(readFileSync(CONFIG_PATH, 'utf8'))
            const s = raw['选题范围'] || {}
            return json(res, 200, {
              ok: true,
              scope: {
                enabled: !!s['启用'],
                direction: s['方向'] || '',
                must: Array.isArray(s['必须要有的词']) ? s['必须要有的词'] : [],
                deny: Array.isArray(s['不要的词']) ? s['不要的词'] : [],
                minRel: Number(s['最低相关分'] || 25),
              },
            })
          } catch (e) {
            return json(res, 500, { ok: false, error: e.message })
          }
        }
        // POST：保存范围
        try {
          const p = await readBody(req)
          const raw = JSON.parse(readFileSync(CONFIG_PATH, 'utf8'))
          if (!raw['选题范围']) raw['选题范围'] = {}
          const s = raw['选题范围']
          if (p.enabled !== undefined) s['启用'] = !!p.enabled
          if (p.direction !== undefined) s['方向'] = String(p.direction).trim()
          if (p.must !== undefined) s['必须要有的词'] = Array.isArray(p.must) ? p.must.filter(Boolean) : []
          if (p.deny !== undefined) s['不要的词'] = Array.isArray(p.deny) ? p.deny.filter(Boolean) : []
          if (p.minRel !== undefined) s['最低相关分'] = Number(p.minRel) || 25

          const text = JSON.stringify(raw, null, 2) + '\n'
          JSON.parse(text) // 写前自检
          writeFileSync(CONFIG_PATH, text, 'utf8')
          json(res, 200, { ok: true, saved: true })
        } catch (e) {
          json(res, 400, { ok: false, error: e.message })
        }
      },
    }))

    // ---- 补料：按「选题范围」的方向拟题（默认）/ 或从 RSS 抓（可选）----
    // 为什么默认拟题而不是 RSS：
    //   RSS 源（少数派/阮一峰/掘金）产出的是技术文，跟公众号写作词表几乎零交集，
    //   实测 7 条标题只 1 条命中关键词。拟题直接按你填的方向生成，命中率高得多。
    // 想看旧行为就传 mode:'rss'。
    disposers.push(ws.register({
      kind: 'prefix',
      path: '/mp-publisher/collect',
      auth: 'required',
      handler: async (req, res) => {
        if (req.method !== 'POST') return json(res, 405, { ok: false, error: '用 POST' })
        try {
          const p = await readBody(req)
          const mode = p.mode === 'rss' ? 'rss' : 'propose'
          const argv = mode === 'rss' ? ['scripts/collect.py'] : ['scripts/propose_topics.py']

          if (mode === 'rss') {
            if (p.maxAdd) argv.push('--max-add', String(p.maxAdd))
          } else {
            if (p.count) argv.push('--count', String(p.count))
          }
          if (p.dryRun) argv.push('--dry-run')

          const job = startJob('collect', argv, { mode, kind: mode }, 0)
          json(res, 200, { ok: true, job: jobView(job, false), mode })
        } catch (e) {
          json(res, 400, { ok: false, error: e.message })
        }
      },
    }))

    // ---- 自动模式：从选题池取一条，跑到草稿箱 ----
    // 与 /run 的区别：不需要传 topic，脚本自己选题并标记已用。
    // 池子空了返回 ok:false + reason:empty_pool，前端据此提示「去补料」。
    disposers.push(ws.register({
      kind: 'prefix',
      path: '/mp-publisher/auto',
      auth: 'required',
      handler: async (req, res) => {
        if (req.method !== 'POST') return json(res, 405, { ok: false, error: '用 POST' })
        try {
          const p = await readBody(req)
          const argv = ['scripts/auto_publish.py']
          if (p.dryRun) argv.push('--dry-run')
          if (p.stopAt && p.stopAt !== 'draft') argv.push('--stop-at', p.stopAt)
          if (p.noAiCover) argv.push('--no-ai-cover')
          if (p.words) argv.push('--words', String(p.words))
          if (p.angle) argv.push('--angle', String(p.angle))

          const job = startJob('auto', argv, { mode: 'auto' }, 1)
          json(res, 200, { ok: true, job: jobView(job, false) })
        } catch (e) {
          json(res, 400, { ok: false, error: e.message })
        }
      },
    }))

    // ---- 起任务 ----
    disposers.push(ws.register({
      kind: 'prefix',
      path: '/mp-publisher/run',
      auth: 'required',
      handler: async (req, res) => {
        if (req.method !== 'POST') return json(res, 405, { ok: false, error: '用 POST' })
        try {
          const p = await readBody(req)
          // 手选池子里的一条出稿：topic/angle 从 topics.json 取，跑成功由 exit 钩子标记已用
          let topicId = ''
          if (p.topicId) {
            const list = readTopics()
            const item = list.find((t) => String(t.id) === String(p.topicId))
            if (!item) return json(res, 404, { ok: false, error: '池子里没有 id=' + p.topicId })
            topicId = String(item.id)
            if (!p.topic) p.topic = topicTitle(item)
            if (!p.angle) p.angle = String(item.angle || '')
          }
          const argv = buildPublishArgv(p)
          const job = startJob('publish', argv, {
            topic: String(p.topic || '').slice(0, 80),
            words: Number(p.words) || 1200,
            topicId,
          }, 1)
          json(res, 200, { ok: true, job: jobView(job, false) })
        } catch (e) {
          json(res, 400, { ok: false, error: e.message })
        }
      },
    }))

    // ---- 查任务（client 轮询这个）----
    disposers.push(ws.register({
      kind: 'prefix',
      path: '/mp-publisher/jobs',
      auth: 'required',
      handler: (req, res) => {
        const url = new URL(req.url, 'http://x')
        const wantId = url.searchParams.get('id')
        if (wantId) {
          const job = jobs.get(wantId)
          if (!job) return json(res, 404, { ok: false, error: '没有这个任务' })
          return json(res, 200, { ok: true, job: jobView(job, true) })
        }
        // 列表：只要最近 20 个，日志只给最后一个（省流量）
        const all = [...jobs.values()].sort((a, b) => (a.startedAt < b.startedAt ? 1 : -1))
        json(res, 200, {
          ok: true,
          jobs: all.slice(0, 20).map((j, i) => jobView(j, i === 0)),
        })
      },
    }))

    // ---- 取消 ----
    disposers.push(ws.register({
      kind: 'prefix',
      path: '/mp-publisher/cancel',
      auth: 'required',
      handler: async (req, res) => {
        if (req.method !== 'POST') return json(res, 405, { ok: false, error: '用 POST' })
        try {
          const { id } = await readBody(req)
          const job = jobs.get(id)
          if (!job) return json(res, 404, { ok: false, error: '没有这个任务' })
          if (job.state === 'running' && job.pid) {
            try { process.kill(job.pid) } catch (e) {}
            job.state = 'cancelled'
            job.endedAt = nowIso()
          }
          json(res, 200, { ok: true, job: jobView(job, false) })
        } catch (e) {
          json(res, 400, { ok: false, error: e.message })
        }
      },
    }))

    // ---- 读配置 ----
    disposers.push(ws.register({
      kind: 'prefix',
      path: '/mp-publisher/config',
      auth: 'required',
      handler: async (req, res) => {
        if (req.method === 'GET') {
          try {
            const raw = JSON.parse(readFileSync(CONFIG_PATH, 'utf8'))
            return json(res, 200, { ok: true, config: raw, path: CONFIG_PATH, projectDir: PROJECT })
          } catch (e) {
            return json(res, 500, { ok: false, error: e.message })
          }
        }
        // POST：设为默认
        try {
          const patch = await readBody(req)
          saveDefaults(patch)
          json(res, 200, { ok: true, saved: true, path: CONFIG_PATH })
        } catch (e) {
          json(res, 400, { ok: false, error: e.message })
        }
      },
    }))

    // ---- 选题池：读 + 手动增删（手打入口）----
    disposers.push(ws.register({
      kind: 'prefix',
      path: '/mp-publisher/topics',
      auth: 'required',
      handler: async (req, res) => {
        try {
          if (req.method === 'POST') {
            const p = await readBody(req)
            const op = String(p.op || '')
            if (op === 'add') {
              const item = addTopic(p)
              const list = readTopics()
              // 必须带 all：界面靠它区分「待用 / 已用」两种态；只回 topics 会把已用的从列表里吞掉
              return json(res, 200, { ok: true, item, ...topicSummary(list), all: list })
            }
            if (op === 'remove') {
              const gone = removeTopic(p.id)
              const list = readTopics()
              return json(res, 200, { ok: true, removed: gone, ...topicSummary(list), all: list })
            }
            if (op === 'markUsed') {
              markTopicUsed(p.id, { draft_title: p.draft_title, draft_media_id: p.draft_media_id })
              const list = readTopics()
              return json(res, 200, { ok: true, ...topicSummary(list), all: list })
            }
            return json(res, 400, { ok: false, error: 'op 只支持 add / remove / markUsed' })
          }
          const list = readTopics()
          json(res, 200, { ok: true, ...topicSummary(list), all: list })
        } catch (e) {
          json(res, 400, { ok: false, error: e.message })
        }
      },
    }))

    // ---- 历史日志文件（重启后还能看）----
    disposers.push(ws.register({
      kind: 'prefix',
      path: '/mp-publisher/log',
      auth: 'required',
      handler: (req, res) => {
        try {
          const url = new URL(req.url, 'http://x')
          const file = url.searchParams.get('file') || ''
          // 只允许读 job 目录下的 .log，防路径穿越
          if (!/^[\w.-]+\.log$/.test(file)) return json(res, 400, { ok: false, error: '文件名不合法' })
          const full = join(JOB_LOG_DIR, file)
          if (!existsSync(full)) return json(res, 404, { ok: false, error: '没有这个日志' })
          const text = readFileSync(full, 'utf8')
          json(res, 200, { ok: true, file, log: text.slice(-200 * 1024) })
        } catch (e) {
          json(res, 500, { ok: false, error: e.message })
        }
      },
    }))

    // 插件卸载/重载时注销所有路由。
    // ctx.effect 的语义：回调立即执行，返回的函数作为清理器。
    // 所以这里包一层：回调返回清理函数，而不是「返回一个返回清理函数的函数」。
    ctx.effect(() => {
      return () => {
        for (const d of disposers) { try { d() } catch (e) { /* 已注销 */ } }
      }
    })
  })
}
