#!/usr/bin/env node
/**
 * AI 数据分析系统 · 真实后端 E2E（Playwright + 系统 Edge headless，无 mock）
 *
 * 用法（项目根目录）：
 *   node scripts/e2e.mjs
 *   E2E_PORT=8791 node scripts/e2e.mjs   # 指定端口（如本机 8790 已被占用时）
 *
 * 行为：
 *   - 使用系统 Edge（headless）与本地真实 FastAPI 服务（127.0.0.1:$E2E_PORT，默认 8790）联调；
 *   - 元数据库使用系统临时目录里的全新 SQLite（AI_META_DB），演示库只读复用 data/demo.duckdb，
 *     不写 data/app.db、不改 data/demo.duckdb、不访问真实数据库/外网；
 *   - 覆盖「30 秒演示 7 步」（MVP §3 v1.1 政务合成版）与验收硬指标（护栏/设置/口径版本回滚/评测 41 条/导出）；
 *   - 关键步骤截图保存至 docs/screenshots/*.jpg（每次覆盖）；失败截图保存至 data/reports/e2e_fail_*.png；
 *   - 结束时停止自己启动的服务并确认 8790 无残留监听；退出码 0=全部通过，1=失败。
 *
 * 可选环境变量：
 *   E2E_PORT=8790         服务端口（默认 8790）
 *   E2E_KEEP_DATA=1       保留临时元数据库目录（默认清理）
 *   E2E_SKIP_SCREENSHOTS=1 不生成 docs/screenshots 截图
 *   E2E_NO_BUILD=1        缺少 frontend/dist 时不自动构建（默认自动 npm run build）
 */
import { createRequire } from 'node:module'
import { spawn, spawnSync } from 'node:child_process'
import fs from 'node:fs'
import net from 'node:net'
import os from 'node:os'
import path from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = path.dirname(fileURLToPath(import.meta.url))
const ROOT = path.resolve(__dirname, '..')
const FRONTEND_DIR = path.join(ROOT, 'frontend')
const DATA_DIR = path.join(ROOT, 'data')
const SHOT_DIR = path.join(ROOT, 'docs', 'screenshots')
const REPORT_DIR = path.join(DATA_DIR, 'reports')
const PORT = Number(process.env.E2E_PORT || 8790)
const BASE = `http://127.0.0.1:${PORT}`
const SKIP_SHOTS = process.env.E2E_SKIP_SCREENSHOTS === '1'

const require = createRequire(path.join(FRONTEND_DIR, 'package.json'))
let chromium
try {
  ;({ chromium } = require('playwright-core'))
} catch (e) {
  console.error('[FATAL] 未找到 playwright-core，请先在 frontend 目录执行：npm i -D playwright-core')
  process.exit(1)
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms))

function assert(cond, message) {
  if (!cond) throw new Error(`断言失败：${message}`)
}

function step(title) {
  console.log(`\n=== ${title} ===`)
}

function info(msg) {
  console.log(`  ${msg}`)
}

function isPortOpen(port, host = '127.0.0.1') {
  return new Promise((resolve) => {
    const s = net.createConnection({ port, host })
    s.setTimeout(800)
    s.once('connect', () => {
      s.destroy()
      resolve(true)
    })
    s.once('error', () => {
      s.destroy()
      resolve(false)
    })
    s.once('timeout', () => {
      s.destroy()
      resolve(false)
    })
  })
}

async function waitPortClosed(port, timeoutMs = 8000) {
  const start = Date.now()
  while (Date.now() - start < timeoutMs) {
    if (!(await isPortOpen(port))) return true
    await sleep(250)
  }
  return !(await isPortOpen(port))
}

async function waitHealth(timeoutMs = 45000) {
  const start = Date.now()
  while (Date.now() - start < timeoutMs) {
    try {
      const res = await fetch(`${BASE}/api/healthz`)
      if (res.ok) {
        const data = await res.json()
        if (data.status === 'ok') return data
      }
    } catch {
      /* not ready */
    }
    await sleep(400)
  }
  throw new Error(`服务未在 ${timeoutMs}ms 内就绪：${BASE}/api/healthz`)
}

function findEdge() {
  const candidates = [
    process.env.MSEDGE_PATH,
    'C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe',
    'C:/Program Files/Microsoft/Edge/Application/msedge.exe',
  ].filter(Boolean)
  for (const p of candidates) {
    if (fs.existsSync(p)) return p
  }
  return null
}

function killTree(pid) {
  if (!pid) return
  try {
    spawnSync('taskkill', ['/PID', String(pid), '/T', '/F'], { stdio: 'ignore' })
  } catch {
    /* ignore */
  }
}

function listenerPids(port) {
  const out = spawnSync('netstat', ['-ano', '-p', 'tcp'], { encoding: 'utf8' }).stdout || ''
  const pids = []
  for (const line of out.split(/\r?\n/)) {
    if (!line.includes('LISTENING')) continue
    if (!new RegExp(`:${port}\\s`).test(line)) continue
    const parts = line.trim().split(/\s+/)
    const pid = parts[parts.length - 1]
    if (/^\d+$/.test(pid) && !pids.includes(pid)) pids.push(pid)
  }
  return pids
}

function ensureFrontendDist() {
  const indexHtml = path.join(FRONTEND_DIR, 'dist', 'index.html')
  if (fs.existsSync(indexHtml)) return
  if (process.env.E2E_NO_BUILD === '1') {
    throw new Error('缺少 frontend/dist/index.html，请先在 frontend 目录执行 npm run build')
  }
  info('未找到 frontend/dist，先执行 npm run build ...')
  const r = spawnSync('npm', ['run', 'build'], {
    cwd: FRONTEND_DIR,
    stdio: 'inherit',
    shell: true,
    timeout: 240000,
  })
  if (r.status !== 0 || !fs.existsSync(indexHtml)) {
    throw new Error('前端构建失败，无法进行 E2E')
  }
}

// --------------------------- 浏览器交互辅助 ---------------------------
async function api(pathname, { method = 'GET', body } = {}) {
  const headers = body !== undefined ? { 'Content-Type': 'application/json' } : undefined
  const res = await fetch(BASE + pathname, {
    method,
    headers,
    body: body !== undefined ? JSON.stringify(body) : undefined,
  })
  const text = await res.text()
  let data = text
  try {
    data = JSON.parse(text)
  } catch {
    /* keep text */
  }
  return { status: res.status, data, headers: res.headers }
}

function apiPath(resp) {
  try {
    return new URL(resp.url()).pathname
  } catch {
    return resp.url()
  }
}

async function waitApi(page, method, pathname, action, timeout = 60000) {
  const [resp] = await Promise.all([
    page.waitForResponse(
      (r) => r.request().method() === method && apiPath(r) === pathname,
      { timeout },
    ),
    action(),
  ])
  const status = resp.status()
  const text = await resp.text()
  let data = text
  try {
    data = JSON.parse(text)
  } catch {
    /* keep text */
  }
  return { status, data }
}

async function waitResponseRe(page, method, pathRe, action, timeout = 60000) {
  const [resp] = await Promise.all([
    page.waitForResponse(
      (r) => r.request().method() === method && pathRe.test(apiPath(r)),
      { timeout },
    ),
    action(),
  ])
  const status = resp.status()
  const text = await resp.text()
  let data = text
  try {
    data = JSON.parse(text)
  } catch {
    /* keep text */
  }
  return { status, data }
}

function dialogByTitle(page, titleText) {
  return page
    .locator('.el-dialog:visible')
    .filter({ has: page.locator('.el-dialog__title').filter({ hasText: titleText }) })
    .last()
}

async function waitNoMessages(page, timeout = 6000) {
  try {
    await page.waitForFunction(() => document.querySelectorAll('.el-message').length === 0, null, { timeout })
  } catch {
    /* 截图前尽力等待 toast 消失，超时不阻断 */
  }
}

async function pickSelectOption(page, selectLocator, optionText, exact = false) {
  await selectLocator.click()
  const items = page.locator('.el-select-dropdown__item:visible')
  await items.first().waitFor({ state: 'visible', timeout: 10000 })
  const escaped = optionText.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')
  const re = exact ? new RegExp(`^\\s*${escaped}\\s*$`) : new RegExp(escaped)
  let target = items.filter({ hasText: re }).first()
  if ((await target.count()) === 0) target = items.filter({ hasText: optionText }).first()
  await target.waitFor({ state: 'visible', timeout: 10000 })
  await target.click()
  await page.waitForTimeout(150)
}

async function addTagByTyping(page, selectLocator, text) {
  const input = selectLocator.locator('input').first()
  await input.focus()
  await input.fill(text)
  await page.waitForTimeout(300)
  const opt = page.locator('.el-select-dropdown__item:visible').filter({ hasText: text }).first()
  if ((await opt.count()) > 0 && (await opt.isVisible().catch(() => false))) {
    await opt.click()
  } else {
    await input.press('Enter')
  }
  await page.waitForTimeout(300)
}

async function nav(page, label, hash) {
  await page.locator('.layout-aside .nav-item').filter({ hasText: label }).first().click()
  await page.waitForFunction((h) => window.location.hash.startsWith(h), hash, { timeout: 10000 })
  await page.waitForTimeout(300)
}

async function findRowByCellText(page, rowLocator, text, colIndex = 0) {
  const rows = rowLocator
  const n = await rows.count()
  for (let i = 0; i < n; i++) {
    const row = rows.nth(i)
    const cell = row.locator('td').nth(colIndex)
    if ((await cell.count()) === 0) continue
    const cellText = (await cell.innerText()).trim()
    if (cellText === text) return row
  }
  return null
}

function qaTableToCsv(table) {
  const cols = table.columns.map((c) => c.name)
  const lines = [cols.join(',')]
  for (const row of table.rows) {
    lines.push(
      cols
        .map((c) => (row[c] === null || row[c] === undefined ? '' : String(row[c])))
        .join(','),
    )
  }
  return lines.join('\n')
}

// --------------------------- 主流程 ---------------------------
const results = []
let passedCount = 0
let failedCount = 0

async function main() {
  // 0) 前置检查
  step('0. 环境准备（端口检查、临时元数据库、启动真实后端）')
  if (await isPortOpen(PORT)) {
    throw new Error(
      `端口 ${PORT} 已被占用。请先停止已有服务（可运行 stop.bat），再重新执行 node scripts/e2e.mjs`,
    )
  }
  ensureFrontendDist()
  if (!fs.existsSync(path.join(DATA_DIR, 'demo.duckdb'))) {
    throw new Error('缺少 data/demo.duckdb，请先运行 .venv\\Scripts\\python.exe scripts\\gen_demo_data.py')
  }
  const demoHashBefore = spawnSync(
    'certutil',
    ['-hashfile', path.join(DATA_DIR, 'demo.duckdb'), 'SHA256'],
    { encoding: 'utf8' },
  ).stdout.trim()

  const tmpDir = fs.mkdtempSync(path.join(os.tmpdir(), 'ai_e2e_'))
  const metaDb = path.join(tmpDir, 'app.db')
  const serverOut = fs.openSync(path.join(tmpDir, 'server.out.log'), 'w')
  const serverErr = fs.openSync(path.join(tmpDir, 'server.err.log'), 'w')
  const py = path.join(ROOT, '.venv', 'Scripts', 'python.exe')
  if (!fs.existsSync(py)) throw new Error(`未找到 Python 虚拟环境：${py}`)

  let serverProc = null
  let browser = null
  let page = null
  const pageErrors = []
  const consoleErrors = []
  const unexpectedApiErrors = []
  const expectedApiErrors = new Map()
  const expectApiError = (pathname, status = 400, times = 1) => {
    const key = `${status} ${pathname}`
    expectedApiErrors.set(key, (expectedApiErrors.get(key) || 0) + times)
  }

  const shot = async (name) => {
    if (SKIP_SHOTS) return
    fs.mkdirSync(SHOT_DIR, { recursive: true })
    const file = path.join(SHOT_DIR, name)
    await page.waitForTimeout(400)
    await page.screenshot({ path: file, type: 'jpeg', quality: 72, fullPage: false })
    let size = fs.statSync(file).size
    if (size > 300 * 1024) {
      await page.screenshot({ path: file, type: 'jpeg', quality: 50, fullPage: false })
      size = fs.statSync(file).size
    }
    info(`截图 docs/screenshots/${name}（${Math.round(size / 1024)} KB）`)
  }

  const run = async (name, fn) => {
    const t0 = Date.now()
    try {
      await fn()
      passedCount += 1
      results.push({ name, pass: true })
      console.log(`  [PASS] ${name} (${((Date.now() - t0) / 1000).toFixed(1)}s)`)
    } catch (err) {
      failedCount += 1
      results.push({ name, pass: false, error: err?.message || String(err) })
      console.error(`  [FAIL] ${name}: ${err?.message || err}`)
      if (page) {
        try {
          fs.mkdirSync(REPORT_DIR, { recursive: true })
          const failShot = path.join(REPORT_DIR, `e2e_fail_${Date.now()}.png`)
          await page.screenshot({ path: failShot, fullPage: false })
          console.error(`  失败截图已保存：${failShot}`)
        } catch {
          /* ignore */
        }
      }
      throw err
    }
  }

  try {
    serverProc = spawn(
      py,
      ['-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', String(PORT), '--app-dir', 'backend'],
      {
        cwd: ROOT,
        env: { ...process.env, AI_META_DB: metaDb, AI_PORT: String(PORT) },
        stdio: ['ignore', serverOut, serverErr],
        windowsHide: true,
      },
    )
    const health = await waitHealth()
    assert(health.status === 'ok', 'healthz status 应为 ok')
    assert(
      health.checks.meta_db.path.toLowerCase() === metaDb.toLowerCase(),
      `meta_db 应为临时库（实际 ${health.checks.meta_db.path}）`,
    )
    info(`healthz ok · 端口 ${PORT} · meta_db=${health.checks.meta_db.path}`)

    const edge = findEdge()
    if (edge) {
      browser = await chromium.launch({ executablePath: edge, headless: true, args: ['--disable-gpu'] })
    } else {
      browser = await chromium.launch({ channel: 'msedge', headless: true })
    }
    const context = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      locale: 'zh-CN',
      acceptDownloads: true,
    })
    page = await context.newPage()
    page.on('pageerror', (e) => pageErrors.push(String(e?.message || e)))
    page.on('console', (m) => {
      if (m.type() !== 'error') return
      const t = m.text()
      if (/Failed to load resource: the server responded with a status of \d+/i.test(t)) return
      if (/net::ERR_/i.test(t)) return
      consoleErrors.push(t)
    })
    page.on('response', (res) => {
      const p = apiPath(res)
      if (!p.startsWith('/api/')) return
      const status = res.status()
      if (status < 400) return
      const key = `${status} ${p}`
      const remain = expectedApiErrors.get(key) || 0
      if (remain > 0) {
        if (remain === 1) expectedApiErrors.delete(key)
        else expectedApiErrors.set(key, remain - 1)
      } else {
        unexpectedApiErrors.push(key)
      }
    })

    // =====================================================================
    // 0. 概览首页：引导清单、数据概况（全部来自真实 API，无记录显示 —）
    // =====================================================================
    step('0. 概览首页：5 步开始体验 + 数据概况统计 + 可关闭 callout')
    await run('打开首页重定向到概览，5 步引导与数据概况来自真实 API，可关闭 callout', async () => {
      await page.goto(`${BASE}/`, { waitUntil: 'domcontentloaded' })
      await page.waitForFunction(() => window.location.hash.startsWith('#/home'), null, { timeout: 15000 })
      await page.locator('.page-title').filter({ hasText: '概览' }).waitFor({ state: 'visible' })

      const callout = page.locator('.onboarding-callout')
      await callout.waitFor({ state: 'visible' })
      assert(
        (await callout.innerText()).includes('第一次使用？跟着上面的步骤走一圈就能看到完整闭环'),
        '应显示首次使用 callout',
      )

      const statCards = page.locator('.stat-card')
      assert((await statCards.count()) === 6, `数据概况应有 6 张统计卡（实际 ${await statCards.count()}）`)
      const statText = await page.locator('.stat-strip').innerText()
      assert(statText.includes('业务表') && statText.includes('6 张'), '应显示业务表 6 张')
      assert(statText.includes('271,671'), '业务表数据总行数应为 271,671')
      assert(statText.includes('生效口径') && statText.includes('13 条'), '应显示生效口径 13 条')
      assert(statText.includes('尚未运行体检') && statText.includes('尚未运行评测'), '未体检/未评测时应显示引导文案')
      const statTexts = await statCards.allInnerTexts()
      assert(
        statTexts.filter((t) => t.includes('—')).length >= 3,
        '尚无记录的统计（体检/问答/评测/对拍）应显示 —，不编造数字',
      )

      const guide = page.locator('.guide-panel')
      const steps = guide.locator('.guide-step')
      assert((await steps.count()) === 5, `开始体验应为 5 步（实际 ${await steps.count()}）`)
      assert((await guide.innerText()).includes('2 / 5'), '刚启动时进度应为 2 / 5（数据源与口径已有数据）')
      const dsStep = guide.locator('.guide-step[data-step="datasource"]')
      assert(await dsStep.evaluate((el) => el.classList.contains('is-done')), '数据源步骤应已完成（有 6 张表）')
      const healthStep = guide.locator('.guide-step[data-step="health"]')
      assert(!(await healthStep.evaluate((el) => el.classList.contains('is-done'))), '体检步骤应未完成')
      assert(
        (await healthStep.getByRole('button', { name: '去体验 →', exact: true }).count()) === 1,
        '未完成步骤应显示主按钮「去体验 →」',
      )
      assert((await guide.locator('.example-btn').count()) === 3, 'AI 问数步骤应提供 3 个示例问题按钮')

      await callout.locator('.callout-close').click()
      await callout.waitFor({ state: 'hidden' })
      assert(
        (await page.evaluate(() => localStorage.getItem('ai_b6_onboarding_callout_dismissed'))) === '1',
        '关闭 callout 应写入 localStorage',
      )

      await page.evaluate(() => window.scrollTo(0, 0))
      await shot('00_home.jpg')
      info('概览实测：6 张统计卡、5 步引导（初始 2 / 5）、3 个示例问题、callout 可关闭')
    })

    // =====================================================================
    // 1. 数据源页：内置演示库 + 6 张表（行数正确）
    // =====================================================================
    step('1. 数据源页：内置演示库 + 6 张表（行数正确）')
    await run('打开数据源页看到内置演示库与 6 张表（行数正确）且保留合成数据声明', async () => {
      await nav(page, '数据源', '#/datasources')
      await page.locator('.page-title').filter({ hasText: '数据源' }).waitFor({ state: 'visible' })

      const dsPanel = page.locator('.panel-datasources')
      await dsPanel.locator('.data-table tbody tr').first().waitFor({ state: 'visible' })
      const dsText = await dsPanel.innerText()
      assert(dsText.includes('内置演示库（政务合成数据）'), '应显示内置演示库数据源')
      assert(dsText.includes('内置演示库'), '应显示 duckdb_demo 类型标签')
      assert(dsText.includes('已连接'), '数据源状态应为已连接')

      const tablePanel = page.locator('.panel-tables')
      await tablePanel.locator('.data-table tbody tr').first().waitFor({ state: 'visible' })
      const rows = tablePanel.locator('.data-table tbody tr')
      assert((await rows.count()) === 6, `表清单应有 6 张表（实际 ${await rows.count()}）`)
      const text = await tablePanel.innerText()
      for (const t of ['cases', 'case_steps', 'case_evals', 'dim_region', 'dim_department', 'dim_item']) {
        assert(text.includes(t), `表清单应包含 ${t}`)
      }
      assert(text.includes('80,002'), 'cases 行数应为 80,002')
      assert(text.includes('161,561'), 'case_steps 行数应为 161,561')
      assert(text.includes('30,018'), 'case_evals 行数应为 30,018')
      assert(text.includes('72'), 'dim_item 行数应为 72')
      const asideText = await page.locator('.layout-aside').innerText()
      assert(
        asideText.includes('演示数据全部为政务政务服务合成数据'),
        '侧栏应保留政务合成数据声明',
      )
      const apiTables = await api('/api/tables')
      assert(apiTables.status === 200 && apiTables.data.total === 6, 'GET /api/tables total=6')
      await tablePanel.scrollIntoViewIfNeeded()
      await shot('01_datasource.jpg')
      await page.evaluate(() => window.scrollTo(0, 0))
    })

    // =====================================================================
    // 2. 数据体检：开始体检 → 18 个问题、概览图、证据、导出
    // =====================================================================
    step('2. 数据体检：开始体检 → 18 个问题 + 概览图 + 证据 + 导出')
    await run('点击开始体检 → 25 规则/7 通过/18 问题，图表与证据齐全，HTML/JSON 导出可用', async () => {
      await nav(page, '数据体检', '#/health')
      const emptyTitle = page.locator('.empty-title').filter({ hasText: '还没有体检记录' })
      await emptyTitle.waitFor({ state: 'visible' })
      const runBtn = page.getByRole('button', { name: '开始体检', exact: true })
      await runBtn.waitFor({ state: 'visible' })
      const { status, data: run } = await waitApi(page, 'POST', '/api/health/run', () => runBtn.click())
      assert(status === 200, `POST /api/health/run 应返回 200（实际 ${status}）`)
      assert(run.rules_total === 25, `规则总数应为 25（实际 ${run.rules_total}）`)
      assert(run.rules_passed === 7, `通过规则应为 7（实际 ${run.rules_passed}）`)
      assert(run.issues_total === 18, `问题总数应为 18（实际 ${run.issues_total}）`)
      assert(run.issues.length === 18, '报告 issues 应为 18 条')
      assert(run.duration_ms < 30000, `耗时 ${run.duration_ms}ms 应 < 30s`)
      // 与预埋故障清单逐条核对：触发规则集合完全一致、无额外告警
      const faults = JSON.parse(fs.readFileSync(path.join(DATA_DIR, 'demo_faults.json'), 'utf8'))
      const triggered = run.issues.map((i) => i.rule_id).sort()
      const expected = [...faults.summary.triggered_rule_ids].sort()
      assert(
        JSON.stringify(triggered) === JSON.stringify(expected),
        `触发规则集合应与 demo_faults.json 一致（实际 ${triggered.join(',')}）`,
      )
      assert(
        run.issues_by_severity.high === 13 &&
          run.issues_by_severity.medium === 4 &&
          run.issues_by_severity.low === 1,
        `严重级别分布应为 13/4/1（实际 ${JSON.stringify(run.issues_by_severity)}）`,
      )
      const typesHit = Object.keys(run.issues_by_rule_type).sort()
      assert(typesHit.length === 7, `应按 7 类规则命中问题（实际 ${typesHit.join(',')}）`)

      const reportCard = page.locator('.report-panel').filter({ hasText: `体检报告 #${run.run_id}` }).first()
      await reportCard.waitFor({ state: 'visible', timeout: 15000 })
      await page.waitForTimeout(500)
      assert((await reportCard.locator('.issue-card').count()) === 18, '页面问题清单应渲染 18 条')
      const repText = await reportCard.innerText()
      for (const kw of ['规则总数', '问题总数', '按规则类型分布', '按严重级别分布', '查看证据（evidence_json', '唯一性']) {
        assert(repText.includes(kw), `体检报告应包含「${kw}」`)
      }
      // 证据与样本默认折叠，点击「查看证据」展开后包含 evidence_json 与修复建议
      const firstIssue = reportCard.locator('.issue-card').first()
      assert(!(await firstIssue.locator('.issue-evidence').isVisible()), '证据区默认应收起')
      await firstIssue.locator('.issue-toggle').click()
      await firstIssue.locator('.issue-evidence').waitFor({ state: 'visible' })
      const evText = await firstIssue.locator('.issue-evidence').innerText()
      assert(evText.includes('evidence_json') && evText.includes('修复建议'), '展开证据后应含 evidence_json 与修复建议')
      assert(evText.includes('case_id') || evText.includes('region_code'), '首条问题证据应含样本字段')
      const boxes = reportCard.locator('.chart-box')
      assert((await boxes.count()) === 2, '体检概览应有 2 个图表容器')
      for (let i = 0; i < 2; i++) {
        const box = boxes.nth(i)
        await box.locator('canvas').first().waitFor({ state: 'visible', timeout: 10000 })
        const inst = await box.getAttribute('_echarts_instance_')
        assert(!!inst, `概览图 ${i + 1} 应初始化 ECharts 实例`)
        const boxInfo = await box.locator('canvas').first().evaluate((c) => ({
          w: c.width,
          h: c.height,
          len: c.toDataURL().length,
        }))
        assert(boxInfo.w > 200 && boxInfo.h > 100 && boxInfo.len > 5000, `概览图 ${i + 1} 应已绘制`)
      }

      // 导出 HTML / JSON
      const htmlHref = await reportCard
        .locator('a.export-link')
        .filter({ hasText: '导出 HTML' })
        .first()
        .getAttribute('href')
      assert(
        htmlHref === `/api/health/runs/${run.run_id}/export?format=html`,
        `HTML 导出链接应正确（实际 ${htmlHref}）`,
      )
      const htmlRes = await fetch(BASE + htmlHref)
      assert(htmlRes.status === 200, `HTML 导出应 200（实际 ${htmlRes.status}）`)
      assert((htmlRes.headers.get('content-type') || '').includes('text/html'), 'HTML 导出 content-type 应为 text/html')
      const html = await htmlRes.text()
      assert(html.includes('体检') && html.includes('case_id') && html.includes('唯一性'), 'HTML 报告应含体检概览与问题清单')
      const jsonHref = await reportCard
        .locator('a.export-link')
        .filter({ hasText: '导出 JSON' })
        .first()
        .getAttribute('href')
      const jsonRes = await fetch(BASE + jsonHref)
      assert(jsonRes.status === 200, `JSON 导出应 200（实际 ${jsonRes.status}）`)
      const jsonRep = await jsonRes.json()
      assert(jsonRep.issues_total === 18 && jsonRep.id === run.run_id, 'JSON 导出应与报告一致')

      await reportCard.locator('.charts').scrollIntoViewIfNeeded()
      await page.evaluate(() => window.scrollBy(0, -230))
      await shot('02_health_report.jpg')
      info(`体检实测：耗时 ${run.duration_ms} ms · 25 规则 · 7 通过 · 18 问题（高 13 / 中 4 / 低 1）`)
    })

    // =====================================================================
    // 3. 口径中心：SQL 导入 → 草案 → 编辑并确认入库
    // =====================================================================
    step('3. 口径中心：粘贴 SQL → 解析草案 → 编辑并确认入库')
    let importedMetricId = ''
    await run('SQL 导入生成草案 → 编辑定义/单位 → 确认入库 → 口径列表出现新口径', async () => {
      await nav(page, '口径中心', '#/metrics')
      await page.getByRole('button', { name: 'SQL 导入', exact: true }).click()
      const impDialog = dialogByTitle(page, 'SQL 导入口径草案')
      await impDialog.waitFor({ state: 'visible' })
      const SQL =
        "SELECT date_trunc('month', finish_time) AS month, COUNT(*) AS cnt " +
        "FROM cases WHERE case_status = '已办结' AND is_overdue = '是' GROUP BY 1"
      await impDialog.locator('input[placeholder="可选，如：办件量.sql"]').fill('专项超期办件月报.sql')
      await impDialog.locator('textarea').first().fill(SQL)
      const { status: impStatus, data: imp } = await waitApi(
        page,
        'POST',
        '/api/metrics/import-sql',
        () => impDialog.getByRole('button', { name: '解析生成草案', exact: true }).click(),
      )
      assert(impStatus === 200, `import-sql 应返回 200（实际 ${impStatus}）`)
      assert(imp.parse_status === 'ok', `parse_status 应为 ok（实际 ${imp.parse_status}）`)
      assert(imp.drafts.length === 1, '应生成 1 条草案')
      const draft = imp.drafts[0]
      assert(draft.name === '专项超期办件月报', `草案名称应取自文件名（实际 ${draft.name}）`)
      assert(draft.base_table === 'cases', 'base_table 应为 cases')
      assert(draft.formula === 'COUNT(*)', 'formula 应为 COUNT(*)')
      assert(draft.time_field === 'cases.finish_time', 'time_field 应为 cases.finish_time')
      assert(
        draft.filters.some((f) => f.field === 'cases.is_overdue' && f.value === '是'),
        '草案应抽取 WHERE 固定过滤',
      )

      const draftCard = impDialog.locator('.draft-card').first()
      await draftCard.waitFor({ state: 'visible' })
      const draftText = await draftCard.innerText()
      assert(draftText.includes('专项超期办件月报') && draftText.includes('COUNT(*)'), '草案卡片应展示名称与公式')
      await draftCard.scrollIntoViewIfNeeded()
      await page
        .locator('.el-message')
        .filter({ hasText: '体检完成' })
        .waitFor({ state: 'hidden', timeout: 5000 })
        .catch(() => {})
      await shot('03_metrics_import.jpg')

      await draftCard.getByRole('button', { name: '编辑草案并确认入库', exact: true }).click()
      const formDialog = dialogByTitle(page, '编辑草案并确认入库')
      await formDialog.waitFor({ state: 'visible' })
      await formDialog
        .locator('textarea[placeholder*="业务定义与口径说明"]')
        .fill('统计已办结且标记为超期的办件按月数量（SQL 导入示例口径）。时间口径：按办结时间 cases.finish_time 归属。')
      await formDialog.locator('input[placeholder="件 / % / 天 / 分 / 元"]').fill('件')
      const { status: confStatus, data: conf } = await waitApi(
        page,
        'POST',
        '/api/metrics/import-sql/confirm',
        () => formDialog.getByRole('button', { name: '确认入库', exact: true }).click(),
      )
      assert(confStatus === 201, `确认入库应返回 201（实际 ${confStatus}）`)
      assert(conf.created?.length === 1, '确认入库应返回 created[0]')
      const created = conf.created[0]
      importedMetricId = created.id
      assert(created.name === '专项超期办件月报' && created.version === 1 && created.status === 'active', '新口径应 v1/active')
      assert(created.unit === '件', '编辑后的单位应为 件')
      assert(created.definition.includes('SQL 导入示例口径'), '编辑后的定义应已保存')
      await formDialog.waitFor({ state: 'hidden' })
      // 关闭导入对话框
      const closeBtn = impDialog.locator('.el-dialog__headerbtn')
      if (await closeBtn.isVisible().catch(() => false)) await closeBtn.click()
      else await page.keyboard.press('Escape')
      await impDialog.waitFor({ state: 'hidden' }).catch(() => {})

      const metricsTable = page.locator('.el-table').first()
      const row = await (async () => {
        for (let i = 0; i < 30; i++) {
          const r = await findRowByCellText(page, metricsTable.locator('.el-table__body tbody tr'), '专项超期办件月报', 0)
          if (r) return r
          await page.waitForTimeout(200)
        }
        return null
      })()
      assert(!!row, '口径列表应出现新导入的口径')
      const rowText = await row.innerText()
      assert(rowText.includes('v1'), '新口径应显示 v1')
      info(`新口径入库：${created.id} · ${created.name} · v${created.version} · active`)
    })

    // =====================================================================
    // 4. AI 问数（provider=none）：表格+图表+口径卡片+SQL+校验；多问法与图表切换
    // =====================================================================
    step('4. AI 问数（provider=none 规则模式）：表格 + 图表 + 口径卡片 + SQL + 校验')
    let ans1 = null
    let ans2 = null
    let ans3 = null
    let ans4 = null

    const askQuestion = async (q) => {
      const ta = page.locator('textarea[placeholder*="请输入中文问题"]')
      await ta.fill(q)
      const { status, data } = await waitApi(page, 'POST', '/api/nlq/ask', () =>
        page.getByRole('button', { name: '提问', exact: true }).click(),
      )
      assert(status === 200, `提问「${q}」应返回 200（实际 ${status}）`)
      await page.locator('.answer-question').filter({ hasText: q }).first().waitFor({ state: 'visible', timeout: 15000 })
      await page.waitForTimeout(450)
      return data
    }
    const ansCardLocator = () =>
      page.locator('.answer-article').first()

    await run('问「上个月各区县的办件量是多少？」→ 表格 9 行 + ECharts 柱图 + 口径依据/SQL/校验（默认折叠可展开）；柱/折/饼/表格切换实例复用且表格常显', async () => {
      await nav(page, 'AI 问数', '#/nlq')
      await page.locator('textarea[placeholder*="请输入中文问题"]').waitFor({ state: 'visible' })
      const settings = await api('/api/settings')
      assert(settings.data.llm.provider === 'none', '演示默认 provider 应为 none')

      ans1 = await askQuestion('上个月各区县的办件量是多少？')
      assert(ans1.id === 1, `首条问答 id 应为 1（实际 ${ans1.id}）`)
      assert(ans1.answer_type === 'answer' && ans1.intent === 'ask_metric', '应为问数 answer/ask_metric')
      assert(ans1.parser === 'rule', 'provider=none 时解析方式应为 rule')
      assert(ans1.plan_used.metric_id === 'm_case_volume', '应命口径 m_case_volume')
      assert(ans1.chart?.type === 'bar', `建议图表应为 bar（实际 ${ans1.chart?.type}）`)
      assert(ans1.table?.row_count === 9, `结果应为 9 行（实际 ${ans1.table?.row_count}）`)
      assert(ans1.table.rows.some((r) => r.region_name === '云河区' && r.value === 534), '应含云河区 534')
      assert(ans1.metric_cards?.length === 1 && ans1.metric_cards[0].id === 'm_case_volume', '应附 1 张口径卡片')
      assert(ans1.generated_sql?.includes('COUNT(*)') && ans1.generated_sql.includes('dim_region'), '应生成确定性 SQL')
      assert(ans1.validation?.ok === true && ans1.validation.filter_satisfied === true, '校验应通过且固定过滤已注入')
      const qa1 = await api('/api/nlq/1')
      assert(qa1.status === 200 && qa1.data.table.row_count === 9, 'GET /api/nlq/1 应可回看完整答案')

      const card = ansCardLocator()
      await card.waitFor({ state: 'visible' })
      const cardText = await card.innerText()
      assert(cardText.includes('规则解析'), '应显示规则解析标签')
      assert(cardText.includes('云河区') && cardText.includes('534'), '摘要应含实测结果')
      assert(cardText.includes('口径依据') && cardText.includes('生成 SQL') && cardText.includes('校验结果'), '依据区应默认显示三条折叠标题')
      assert(!(await card.locator('.sql-block').isVisible()), '生成 SQL 默认应收起')
      const disclosureByTitle = (titleText) =>
        card
          .locator('.disclosure')
          .filter({ has: page.locator('.disclosure-title', { hasText: titleText }) })
          .first()
      // 展开「口径依据」：口径卡片凭据齐全
      const metricDisc = disclosureByTitle('口径依据（')
      await metricDisc.locator('.disclosure-head').click()
      const metricText = await metricDisc.innerText()
      for (const kw of ['办件量', 'm_case_volume', '口径卡片', 'v1', '生效中', '别名', '主表', '时间字段', '聚合公式', '可用维度', '固定过滤', '负责人']) {
        assert(metricText.includes(kw), `口径依据展开后应包含「${kw}」`)
      }
      // 展开「生成 SQL」
      const sqlDisc = disclosureByTitle('生成 SQL')
      await sqlDisc.locator('.disclosure-head').click()
      await sqlDisc.locator('.sql-block').waitFor({ state: 'visible' })
      const sqlText = await sqlDisc.locator('.sql-block').innerText()
      assert(sqlText.includes('SELECT') && sqlText.includes('COUNT(*)'), '生成 SQL 应含 SELECT 与 COUNT(*)')
      assert(sqlText.includes('dim_region') && sqlText.includes('已撤销'), '生成 SQL 应含维度关联与固定过滤')
      // 展开「校验结果」
      const valDisc = disclosureByTitle('校验结果（')
      await valDisc.locator('.disclosure-head').click()
      const valText = await valDisc.innerText()
      for (const kw of ['通过', '非空：是', '结果行数：9', '固定过滤注入：是', '耗时', 'filter_satisfied']) {
        assert(valText.includes(kw), `校验结果展开后应包含「${kw}」`)
      }
      // 收起依据区，回到安静的阅读流
      await metricDisc.locator('.disclosure-head').click()
      await sqlDisc.locator('.disclosure-head').click()
      await valDisc.locator('.disclosure-head').click()

      const tableRows = card.locator('.result-table tbody tr')
      assert((await tableRows.count()) === 9, `结果表格应常显 9 行（实际 ${await tableRows.count()}）`)
      assert(await tableRows.first().isVisible(), '结果表格应可见')

      const canvasWrap = card.locator('.chart-canvas')
      await canvasWrap.waitFor({ state: 'visible', timeout: 10000 })
      const inst0 = await canvasWrap.getAttribute('_echarts_instance_')
      assert(!!inst0, '图表应初始化 ECharts 实例')
      const cInfo0 = await canvasWrap.locator('canvas').first().evaluate((c) => ({
        w: c.width,
        h: c.height,
        len: c.toDataURL().length,
      }))
      assert(cInfo0.w > 200 && cInfo0.h > 100 && cInfo0.len > 5000, '柱状图应已绘制')

      // 切换折线/饼/表格/柱状：实例复用（平滑刷新，不整块重建），表格始终可见
      const clickChartType = async (label) => {
        await card.locator('.el-radio-button').filter({ hasText: label }).first().click()
        await page.waitForTimeout(350)
      }
      await clickChartType('折线图')
      assert((await canvasWrap.getAttribute('_echarts_instance_')) === inst0, '切折线图应复用同一 ECharts 实例')
      assert(await canvasWrap.locator('canvas').first().isVisible(), '折线图应可见')
      await clickChartType('饼图')
      assert((await canvasWrap.getAttribute('_echarts_instance_')) === inst0, '切饼图应复用同一 ECharts 实例')
      assert(await canvasWrap.locator('canvas').first().isVisible(), '饼图应可见')
      await clickChartType('仅表格')
      assert(!(await canvasWrap.isVisible()), '仅表格时画布应隐藏')
      assert((await tableRows.count()) === 9 && (await tableRows.first().isVisible()), '仅表格时结果表格仍可见')
      await clickChartType('柱状图')
      assert((await canvasWrap.getAttribute('_echarts_instance_')) === inst0, '切回柱状图应复用同一 ECharts 实例')
      assert(await canvasWrap.locator('canvas').first().isVisible(), '柱状图应可见')

      await card.locator('.chart-wrap').evaluate((el) => el.scrollIntoView({ block: 'start' }))
      await page.evaluate(() => window.scrollBy(0, -96))
      await shot('04_nlq_answer.jpg')
    })

    await run('时间趋势问法默认折线；单值默认指标卡；双维度默认表格（无图表切换）', async () => {
      const card = ansCardLocator()
      ans2 = await askQuestion('今年每个月的办件量趋势如何？')
      assert(ans2.plan_used.granularity === 'month', '应识别按月粒度')
      assert(ans2.chart?.type === 'line', `时间维度默认建议折线（实际 ${ans2.chart?.type}）`)
      assert(ans2.table?.row_count === 12, '今年按月应有 12 行')
      const active2 = (await card.locator('.el-radio-button.is-active').first().innerText()).trim()
      assert(active2 === '折线图', `时间趋势默认应选中折线图（实际 ${active2}）`)
      assert((await card.locator('.result-table tbody tr').count()) === 12, '表格应始终可见 12 行')
      await card.locator('.chart-canvas').waitFor({ state: 'visible', timeout: 10000 })
      assert((await card.locator('.chart-canvas canvas').first().evaluate((c) => c.width)) > 200, '折线图应绘制')

      ans3 = await askQuestion('上个月云河区的办件量是多少？')
      assert(ans3.chart?.type === 'metric', '0 维 1 指标应建议指标卡')
      assert(ans3.table?.row_count === 1 && ans3.table.rows[0].value === 534, '单值应为 534')
      const tile = card.locator('.metric-tile')
      await tile.waitFor({ state: 'visible' })
      assert((await tile.innerText()).includes('534'), '指标卡应显示 534 件')
      assert((await card.locator('.el-radio-button').count()) === 2, '单值仅提供 指标卡/仅表格 两种切换')
      assert((await card.locator('.result-table tbody tr').count()) === 1, '单值时表格仍可见')
      await card.locator('.el-radio-button').filter({ hasText: '仅表格' }).click()
      await page.waitForTimeout(250)
      assert(!(await tile.isVisible()), '切到仅表格后指标卡隐藏')

      ans4 = await askQuestion('上个月各区县各部门的办件量是多少？')
      assert(ans4.plan_used.dimensions.length === 2, '应识别 region+dept 两个维度')
      assert(ans4.chart?.type === 'table', '2+ 维应建议表格')
      assert(ans4.table?.row_count === 90, `双维度应有 90 行（实际 ${ans4.table?.row_count}）`)
      const card4Text = await card.innerText()
      assert(card4Text.includes('多个分组维度'), '双维度应提示以表格展示')
      assert((await card.locator('.el-radio-button').count()) === 0, '双维度不提供图表切换')
      assert(!(await card.locator('.chart-canvas').isVisible().catch(() => false)), '双维度不显示画布')
      assert((await card.locator('.result-table tbody tr').count()) === 90, '双维度表格应 90 行')
      info('问数图表规则实测：bar(1 维)/line(时间趋势)/metric(单值)/table(2 维) 全部符合 §7.5')
    })

    // =====================================================================
    // 5. 概念解释（无 SQL、无表格，引用术语与口径定义）
    // =====================================================================
    step('5. 概念解释：办件质效和绩效考核有什么区别？')
    let ans5 = null
    await run('问「办件质效和绩效考核有什么区别？」→ 解释 + 引用术语/口径，无 SQL 无表格', async () => {
      const card = ansCardLocator()
      ans5 = await askQuestion('办件质效和绩效考核有什么区别？')
      assert(ans5.answer_type === 'answer' && ans5.intent === 'explain_concept', '应为概念解释')
      assert(ans5.table === null && ans5.generated_sql === null && ans5.validation === null, '概念解释不应执行 SQL')
      assert(ans5.explanation?.terms?.length >= 2, '应解释至少 2 个术语')
      assert(ans5.explanation.citations.some((c) => c.source === 'glossary'), '应引用术语表')
      const cardText = await card.innerText()
      assert(cardText.includes('概念解释'), '应显示概念解释标签')
      assert(cardText.includes('办件质效') && cardText.includes('部门绩效考核'), '应展示两个术语')
      assert(cardText.includes('引用来源') && cardText.includes('术语 · 办件质效'), '应展示引用来源')
      assert((await card.locator('.el-table').count()) === 0, '概念解释不应出现表格')
      assert(!cardText.includes('生成 SQL（确定性编译器生成'), '概念解释不应出现生成 SQL 区')
      assert(
        (await card.locator('.disclosure-title').filter({ hasText: '生成 SQL' }).count()) === 0,
        '概念解释不应出现生成 SQL 折叠项',
      )
      assert(
        (await card.locator('.disclosure-title').filter({ hasText: '校验结果' }).count()) === 0,
        '概念解释不应出现校验结果折叠项',
      )
      assert((await card.locator('.sql-block:visible').count()) === 0, '概念解释不应展示 SQL 代码块')
      assert((await card.locator('.chart-wrap').count()) === 0, '概念解释不应出现图表')
      assert((await card.locator('.chart-canvas').count()) === 0, '概念解释不应出现图表画布')
      await card.locator('.summary-block').scrollIntoViewIfNeeded()
      await page.evaluate(() => window.scrollBy(0, -110))
      await shot('05_nlq_explain.jpg')
    })

    // =====================================================================
    // 验收项：评测页 run 41 条（accuracy 1.0、baseline skipped 文案）
    // =====================================================================
    step('6a. 反馈与评测页：一键运行评测 41 条（accuracy 1.0、baseline skipped）')
    let eval41RunId = 0
    await run('勾选裸 LLM 基线并一键运行评测 → 41/41、准确率 100%、baseline skipped 文案明确', async () => {
      await nav(page, '反馈与评测', '#/feedback')
      await page.getByRole('button', { name: '一键运行评测', exact: true }).waitFor({ state: 'visible' })
      const settings = await api('/api/settings')
      assert(settings.data.llm.provider === 'none', '评测前 provider 应为 none')
      const providerNote = page.locator('.provider-note').filter({ hasText: '未配置模型（provider=none）' })
      assert((await providerNote.count()) > 0, '应提示未配置模型 provider=none')
      const baselineCheckbox = page.locator('.el-checkbox').filter({ hasText: '同时运行裸 LLM 基线' }).first()
      if (!(await baselineCheckbox.evaluate((el) => el.classList.contains('is-checked')))) {
        await baselineCheckbox.click()
      }
      const { status, data: ev } = await waitApi(page, 'POST', '/api/eval/run', () =>
        page.getByRole('button', { name: '一键运行评测', exact: true }).click(),
      )
      assert(status === 201, `POST /api/eval/run 应返回 201（实际 ${status}）`)
      eval41RunId = ev.id
      assert(ev.total_cases === 41 && ev.passed_cases === 41, `应为 41/41（实际 ${ev.passed_cases}/${ev.total_cases}）`)
      assert(ev.accuracy === 1, `accuracy 应为 1.0（实际 ${ev.accuracy}）`)
      assert(ev.mode === 'rule' && ev.model === null, '模式应为 rule、模型为空')
      assert(ev.baseline_status === 'skipped', 'baseline_status 应为 skipped')
      assert(ev.baseline_total === null && ev.baseline_passed === null && ev.baseline_accuracy === null, '跳过时基线数字必须为 null')
      assert(
        ev.baseline_note === '未配置 LLM（provider=none），裸 LLM 基线跳过',
        `baseline_note 应明确跳过原因（实际 ${ev.baseline_note}）`,
      )
      assert(
        ev.by_behavior.ask.passed === 27 &&
          ev.by_behavior.clarify.passed === 4 &&
          ev.by_behavior.explain.passed === 10,
        `分行为应为 ask 27/27、clarify 4/4、explain 10/10（实际 ${JSON.stringify(ev.by_behavior)}）`,
      )

      const resultBox = page.locator('#eval-run-result')
      await resultBox.waitFor({ state: 'visible', timeout: 15000 })
      await page.waitForTimeout(300)
      const text = await resultBox.innerText()
      assert(text.includes('41 / 41'), '应显示 41 / 41')
      assert(text.includes('100.00%'), '应显示 100.00%')
      assert(text.includes('未配置模型，基线跳过'), '应显示「未配置模型，基线跳过」')
      assert(text.includes('未配置 LLM（provider=none），裸 LLM 基线跳过'), '应显示 skipped 说明文案')
      assert((await resultBox.locator('.el-table__body tbody tr').count()) === 41, '逐条结果应展示 41 行')
      assert((await page.locator('#eval-run-result .el-table__body tbody tr').filter({ hasText: '通过' }).count()) >= 41, '逐条结果应全部通过')
      await waitNoMessages(page)
      await resultBox.evaluate((el) => el.scrollIntoView({ block: 'start' }))
      await page.evaluate(() => window.scrollBy(0, -78))
      await shot('08_eval_41.jpg')
      info(`评测实测：41 条 · 41/41 · accuracy=1.0 · baseline=skipped（${ev.baseline_note}）`)
    })

    // =====================================================================
    // 7. 反馈闭环：点踩 → 待修复 → 改口径（加同义词）→ 沉淀回归 → 重跑通过 → 已修复
    // =====================================================================
    step('6b. 反馈闭环：点踩（口径不对）→ 待修复 → 沉淀回归（修正前失败）→ 加同义词 v2 → 重跑回归通过 → 已修复')
    let fbId = 0
    let ans6 = null
    let fbCaseId = ''
    await run('对「业务办理量」答不上来的问数点👎→反馈进入待修复', async () => {
      await nav(page, 'AI 问数', '#/nlq')
      ans6 = await askQuestion('上个月各区县的业务办理量是多少？')
      assert(ans6.answer_type === 'clarification' && ans6.intent === 'other', '未加同义词前系统答不上来（反问/不支持）')
      assert(ans6.clarification?.reason === 'unsupported', `当前应为 unsupported（实际 ${ans6.clarification?.reason}）`)
      assert(ans6.table === null && ans6.generated_sql === null, '反问不应执行 SQL / 返回表格')

      const card = ansCardLocator()
      await card.getByRole('button', { name: /有问题/ }).click()
      const downForm = card.locator('.down-form')
      await downForm.waitFor({ state: 'visible' })
      await pickSelectOption(page, downForm.locator('.el-select').first(), '口径不对', true)
      await downForm
        .locator('textarea')
        .fill('问题里的「业务办理量」就是办件量，但系统没识别出口径；应识别为办件量并按受理时间统计。')
      await downForm
        .locator('input[placeholder*="正确值"]')
        .fill('期望口径：办件量（m_case_volume），维度：区县（region），时间：上个月')
      const { status, data: fb } = await waitApi(page, 'POST', '/api/feedback', () =>
        downForm.getByRole('button', { name: '提交点踩反馈', exact: true }).click(),
      )
      assert(status === 201, `POST /api/feedback 应返回 201（实际 ${status}）`)
      fbId = fb.id
      assert(fb.id === 1 && fb.qa_id === ans6.id && fb.rating === 'down', '反馈应为 #1（down）')
      assert(fb.error_type === 'metric_wrong' && fb.status === 'open' && fb.regression_case_id === null, '错误类型应为口径不对、状态待修复')
      await page.locator('.el-message').filter({ hasText: '已提交点踩反馈' }).first().waitFor({ state: 'visible' })
      info(`反馈 #${fb.id} 已创建：qa_id=${fb.qa_id} error_type=${fb.error_type} status=${fb.status}`)
    })

    await run('反馈与评测页「待修复」出现该条 → 沉淀回归用例（修正期望口径）→ 重跑回归：修正前 FAIL', async () => {
      await nav(page, '反馈与评测', '#/feedback')
      const fbList = page.locator('.fb-list')
      await fbList.locator('.fb-card').first().waitFor({ state: 'visible', timeout: 15000 })
      const fbRow = await (async () => {
        for (let i = 0; i < 30; i++) {
          const cards = fbList.locator('.fb-card')
          const n = await cards.count()
          for (let j = 0; j < n; j++) {
            const r = cards.nth(j)
            const t = await r.innerText()
            if (t.includes('业务办理量') && t.includes('待修复') && t.includes('口径不对')) return r
          }
          await page.waitForTimeout(200)
        }
        return null
      })()
      assert(!!fbRow, '「待修复」列表应出现该反馈')
      await fbRow.getByRole('button', { name: '沉淀为回归用例', exact: true }).click()
      const regDialog = dialogByTitle(page, '沉淀为回归用例（可修正期望口径）')
      await regDialog.waitFor({ state: 'visible' })
      await regDialog.locator('input[placeholder="例如 m_case_volume"]').fill('m_case_volume')
      await regDialog.locator('input[placeholder*="维度编码"]').fill('region')
      await regDialog.locator('input[placeholder*="JSON"]').fill('{"type":"last_month"}')
      const { status, data: updated } = await waitApi(page, 'PUT', `/api/feedback/${fbId}`, () =>
        regDialog.getByRole('button', { name: '确认沉淀', exact: true }).click(),
      )
      assert(status === 200, `沉淀回归用例应 200（实际 ${status}）`)
      fbCaseId = updated.regression_case_id
      assert(fbCaseId === 'fb_1', `回归用例 ID 应为 fb_1（实际 ${fbCaseId}）`)
      await regDialog.waitFor({ state: 'hidden' })
      const caseInfo = await api('/api/eval/cases?source=feedback')
      assert(caseInfo.data.total === 1 && caseInfo.data.items[0].id === 'fb_1', 'eval_cases 应出现 fb_1')
      assert(
        caseInfo.data.items[0].expected_metric_id === 'm_case_volume' &&
          caseInfo.data.items[0].expected_dimensions.includes('region'),
        'fb_1 期望口径/维度应来自修正后的填写',
      )

      // 修正前重跑回归：应失败（系统仍答不上来）
      const btn = (await fbRow.locator('button').filter({ hasText: '重跑回归' }).count())
        ? fbRow.locator('button').filter({ hasText: '重跑回归' }).first()
        : page.locator('.el-table__body tbody tr').filter({ hasText: '业务办理量' }).first().locator('button').filter({ hasText: '重跑回归' }).first()
      const { status: rs, data: runFail } = await waitApi(page, 'POST', '/api/eval/run', () => btn.click())
      assert(rs === 201, `重跑回归应 201（实际 ${rs}）`)
      assert(runFail.total_cases === 1 && runFail.case_results[0].case_id === 'fb_1', '本次只跑 fb_1')
      assert(runFail.passed_cases === 0 && runFail.case_results[0].passed === false, '修正前 fb_1 应失败')
      const reason = runFail.case_results[0].failure_reason || ''
      assert(reason.length > 0, '失败应给出 failure_reason')
      await page.locator('#eval-run-result').waitFor({ state: 'visible' })
      await page.waitForTimeout(300)
      assert((await page.locator('#eval-run-result').innerText()).includes('失败'), '页面应展示回归失败结果')
      info(`修正前回归 fb_1：FAIL（${reason}）`)
    })

    await run('口径中心给办件量加同义词「业务办理量」→ 保存生成 v2', async () => {
      await nav(page, '口径中心', '#/metrics')
      const metricsTable = page.locator('.el-table').first()
      await page.locator('.el-table__body tbody tr').filter({ hasText: '办件量' }).first().waitFor({ state: 'visible' })
      const row = await findRowByCellText(page, metricsTable.locator('.el-table__body tbody tr'), '办件量', 0)
      assert(!!row, '应找到办件量口径行')
      await row.getByRole('button', { name: '编辑', exact: true }).click()
      const editDialog = dialogByTitle(page, '编辑口径 · m_case_volume')
      await editDialog.waitFor({ state: 'visible' })
      const aliasItem = editDialog.locator('.el-form-item').filter({ hasText: '别名 / 同义词' }).first()
      await addTagByTyping(page, aliasItem.locator('.el-select').first(), '业务办理量')
      const aliasText = await aliasItem.innerText()
      assert(aliasText.includes('业务办理量'), '别名选择器应出现新同义词 业务办理量')
      await editDialog
        .locator('input[placeholder*="不填默认：更新口径"]')
        .fill('新增同义词：业务办理量（反馈 #1 修复）')
      const { status, data: m2 } = await waitApi(page, 'PUT', '/api/metrics/m_case_volume', () =>
        editDialog.getByRole('button', { name: '保存（生成新版本）', exact: true }).click(),
      )
      assert(status === 200, `PUT 口径应 200（实际 ${status}）`)
      assert(m2.version === 2, `版本应递增到 v2（实际 v${m2.version}）`)
      assert(m2.aliases.includes('业务办理量'), '新版本别名应包含业务办理量')
      assert(m2.change_note === '新增同义词：业务办理量（反馈 #1 修复）', '版本说明应记录修复原因')
      await editDialog.waitFor({ state: 'hidden' })
      const row2 = await findRowByCellText(page, metricsTable.locator('.el-table__body tbody tr'), '办件量', 0)
      assert((await row2.innerText()).includes('v2'), '口径列表应显示 v2')
      const versions = await api('/api/metrics/m_case_volume/versions')
      assert(versions.data.total === 2, '版本历史应有 v1、v2 两个版本')
      info('口径 m_case_volume 修订为 v2：aliases 新增「业务办理量」')
    })

    await run('回到反馈与评测：重跑回归 fb_1 通过 → 反馈置「已修复」+ 说明', async () => {
      await nav(page, '反馈与评测', '#/feedback')
      const fbList = page.locator('.fb-list')
      await fbList.locator('.fb-card').first().waitFor({ state: 'visible', timeout: 15000 })
      const findFbRow = async () => {
        const cards = fbList.locator('.fb-card')
        const n = await cards.count()
        for (let i = 0; i < n; i++) {
          if ((await cards.nth(i).innerText()).includes('业务办理量')) return cards.nth(i)
        }
        return null
      }
      const fbRow = await findFbRow()
      assert(!!fbRow, '应找到反馈卡片')
      const rerunBtn = fbRow.locator('button').filter({ hasText: '重跑回归' }).first()
      await rerunBtn.waitFor({ state: 'visible' })
      const { status: rs, data: runPass } = await waitApi(page, 'POST', '/api/eval/run', () => rerunBtn.click())
      assert(rs === 201, `重跑回归应 201（实际 ${rs}）`)
      assert(runPass.total_cases === 1 && runPass.passed_cases === 1, `修正后 fb_1 应通过（实际 ${runPass.passed_cases}/${runPass.total_cases}）`)
      assert(runPass.accuracy === 1 && runPass.case_results[0].passed === true, 'fb_1 passed=true、accuracy=1')
      const checks = runPass.case_results[0].checks
      for (const c of ['behavior', 'metric_id', 'dimensions', 'time_range', 'result']) {
        assert(checks.some((x) => x.name === c && x.ok === true), `fb_1 检查项 ${c} 应通过`)
      }
      await page.locator('#eval-run-result').waitFor({ state: 'visible' })
      await page.waitForTimeout(300)
      assert((await page.locator('#eval-run-result').innerText()).includes('1 / 1'), '页面应展示 1 / 1 通过')
      await page.locator('.el-message').filter({ hasText: '通过' }).first().waitFor({ state: 'visible' })

      // 标记已修复 + 说明
      const fbRow2 = await findFbRow()
      await fbRow2.getByRole('button', { name: '标记已修复', exact: true }).click()
      const resDialog = dialogByTitle(page, '标记已修复')
      await resDialog.waitFor({ state: 'visible' })
      const noteText = '已为办件量新增同义词「业务办理量」（口径 v2），回归用例 fb_1 重跑通过。'
      await resDialog.locator('textarea').fill(noteText)
      const { status: fs, data: fixed } = await waitApi(page, 'PUT', `/api/feedback/${fbId}`, () =>
        resDialog.getByRole('button', { name: '保存', exact: true }).click(),
      )
      assert(fs === 200, `置已修复应 200（实际 ${fs}）`)
      assert(fixed.status === 'fixed', `反馈状态应为 fixed（实际 ${fixed.status}）`)
      assert(fixed.resolution_note === noteText && fixed.regression_case_id === 'fb_1', '处理说明与回归用例应保存')
      await resDialog.waitFor({ state: 'hidden' })
      await page.waitForTimeout(400)
      const finalRow = await findFbRow()
      const finalText = await finalRow.innerText()
      assert(finalText.includes('已修复') && finalText.includes('fb_1') && finalText.includes('重跑通过'), '页面反馈行应显示已修复/回归用例/说明')
      await waitNoMessages(page)
      await finalRow.evaluate((el) => el.scrollIntoView({ block: 'start' }))
      await page.evaluate(() => window.scrollBy(0, -96))
      await shot('06_feedback_regression.jpg')
      info('反馈闭环实测：open → 沉淀 fb_1（FAIL）→ 口径 v2 → 重跑 fb_1（PASS）→ fixed')
    })

    // =====================================================================
    // 8. 对拍页：SQL vs 内联 CSV、QA 历史 vs 内联 CSV，PASS/FAIL、导出、历史回看
    // =====================================================================
    step('7. 对拍页：PASS（QA 历史 vs 内联 CSV）+ FAIL（SQL vs 内联 CSV）+ 导出 + 历史回看')
    await run('对拍 ①QA 历史 vs 内联 CSV → PASS；②SQL vs 内联 CSV → FAIL（行数差/键差集/字段差异/聚合对拍）；导出 HTML/JSON；历史回看', async () => {
      await nav(page, '对拍', '#/diff')
      await page.getByRole('button', { name: '开始对拍', exact: true }).waitFor({ state: 'visible' })
      const sideA = page.locator('.side-box').filter({ hasText: 'A 侧来源' }).first()
      const sideB = page.locator('.side-box').filter({ hasText: 'B 侧来源' }).first()
      const nameInput = page.locator('input[placeholder="例如：月度办件量对拍"]')

      // ---- PASS：A=QA 历史#1，B=内联 CSV（复制自 #1 结果），key=region,region_name ----
      await page.locator('input[placeholder="例如：月度办件量对拍"]').fill('问数答案基线对拍（QA vs CSV）')
      await pickSelectOption(page, sideA.locator('.el-form-item').filter({ hasText: '类型' }).first().locator('.el-select'), 'QA 历史答案', true)
      await sideA.locator('input[placeholder="可选，例如：A侧：演示库直接统计"]').fill('A侧：问数历史 #1')
      await pickSelectOption(
        page,
        sideA.locator('.el-form-item').filter({ hasText: '从历史选' }).first().locator('.el-select'),
        '#1 上个月各区县的办件量是多少？',
      )
      await page.waitForTimeout(350)
      await sideB.locator('input[placeholder="可选，例如：B侧：基线 CSV"]').fill('B侧：基线 CSV（复制自问数结果）')
      const csvPass = qaTableToCsv(ans1.table)
      await sideB.locator('textarea[placeholder*="粘贴 CSV"]').fill(csvPass)
      await page.waitForTimeout(200)
      const keysSelect = page.locator('.el-form-item').filter({ hasText: '对齐键' }).first().locator('.el-select')
      await addTagByTyping(page, keysSelect, 'region')
      await addTagByTyping(page, keysSelect, 'region_name')
      const cmpSelect = page.locator('.el-form-item').filter({ hasText: '对比列' }).first().locator('.el-select')
      await addTagByTyping(page, cmpSelect, 'value')
      await page.getByRole('button', { name: '+ 添加聚合对拍项', exact: true }).click()
      const aggRow = page.locator('.agg-row').first()
      await aggRow.locator('input[placeholder*="名称"]').fill('总计')
      await addTagByTyping(page, aggRow.locator('.el-select').nth(1), 'value')
      const { status: s1, data: d1 } = await waitApi(page, 'POST', '/api/diff/run', () =>
        page.getByRole('button', { name: '开始对拍', exact: true }).click(),
      )
      assert(s1 === 200, `对拍应返回 200（实际 ${s1}）`)
      assert(d1.status === 'PASS', `QA 历史 vs CSV 应 PASS（实际 ${d1.status}：${d1.summary}）`)
      assert(d1.row_count.a === 9 && d1.row_count.b === 9 && d1.row_count.diff === 0, '行数应为 9 vs 9、差 0')
      assert(d1.key_check.ok === true && d1.field_diff.diff_rows === 0, '键唯一、无字段差异')
      assert(d1.aggregation_diff.length === 1 && d1.aggregation_diff[0].all_equal === true, '聚合对拍应一致')
      const diffCard = page.locator('.el-card').filter({ hasText: /对拍结果 #/ }).first()
      await diffCard.waitFor({ state: 'visible', timeout: 15000 })
      let diffText = await diffCard.innerText()
      for (const kw of ['PASS 通过', '键唯一性检查', '键差集（全外连接）', '字段差异', '聚合对拍', '结论 PASS']) {
        assert(diffText.includes(kw), `对拍结果应展示「${kw}」`)
      }
      const htmlHref1 = await diffCard.locator('a.export-link').filter({ hasText: '导出 HTML 报告' }).getAttribute('href')
      assert(htmlHref1 === `/api/diff/${d1.id}/export?format=html`, 'HTML 导出链接应正确')
      const h1 = await fetch(BASE + htmlHref1)
      assert(h1.status === 200 && (await h1.text()).includes('PASS'), 'PASS 导出 HTML 应可用且含 PASS')
      const j1 = await fetch(BASE + `/api/diff/${d1.id}/export?format=json`)
      assert(j1.status === 200 && (await j1.json()).status === 'PASS', 'PASS 导出 JSON 应可用')

      // ---- FAIL：SQL vs 内联 CSV ----
      await page.getByRole('button', { name: '重置配置', exact: true }).click()
      await page.waitForTimeout(250)
      await page.locator('input[placeholder="例如：月度办件量对拍"]').fill('月度办件量对拍（SQL vs 基线 CSV）')
      await sideA.locator('input[placeholder="可选，例如：A侧：演示库直接统计"]').fill('A侧：演示库直接统计（SQL）')
      await sideA
        .locator('textarea[placeholder*="单条只读 SELECT"]')
        .fill("SELECT region_code, COUNT(*) AS cnt FROM cases WHERE case_status <> '已撤销' GROUP BY 1")
      await sideB.locator('input[placeholder="可选，例如：B侧：基线 CSV"]').fill('B侧：基线 CSV')
      await sideB.locator('textarea[placeholder*="粘贴 CSV"]').fill('region_code,cnt\nQC01,1\nQC02,2\nQC99,5')
      await page.waitForTimeout(200)
      const keysSelect2 = page.locator('.el-form-item').filter({ hasText: '对齐键' }).first().locator('.el-select')
      await addTagByTyping(page, keysSelect2, 'region_code')
      const cmpSelect2 = page.locator('.el-form-item').filter({ hasText: '对比列' }).first().locator('.el-select')
      await addTagByTyping(page, cmpSelect2, 'cnt')
      await page.getByRole('button', { name: '+ 添加聚合对拍项', exact: true }).click()
      const aggRow2 = page.locator('.agg-row').first()
      await aggRow2.locator('input[placeholder*="名称"]').fill('总计')
      await addTagByTyping(page, aggRow2.locator('.el-select').nth(1), 'cnt')
      const { status: s2, data: d2 } = await waitApi(page, 'POST', '/api/diff/run', () =>
        page.getByRole('button', { name: '开始对拍', exact: true }).click(),
      )
      assert(s2 === 200, `对拍应返回 200（实际 ${s2}）`)
      assert(d2.status === 'FAIL', `SQL vs CSV 应 FAIL（实际 ${d2.status}）`)
      assert(d2.side_a.row_count === 9 && d2.side_b.row_count === 3 && d2.row_count.diff === 6, '行数应为 9 vs 3、差 +6')
      assert(
        d2.key_diff.only_in_a_count === 7 && d2.key_diff.only_in_b_count === 1 && d2.key_diff.common_count === 2,
        `键差集应为 A\\B 7、B\\A 1、common 2（实际 ${JSON.stringify(d2.key_diff)}）`,
      )
      assert(d2.field_diff.diff_rows === 2 && d2.field_diff.by_column[0].column === 'cnt', '字段差异应为 cnt 列 2 行')
      assert(d2.aggregation_diff.length === 1 && d2.aggregation_diff[0].all_equal === false, '聚合对拍应不一致')
      await page.waitForTimeout(400)
      diffText = await diffCard.innerText()
      for (const kw of ['FAIL 不一致', '行数差', '键差集', '字段差异', '聚合对拍', '总计', '不一致', 'FAIL']) {
        assert(diffText.includes(kw), `FAIL 对拍结果应展示「${kw}」`)
      }
      const htmlHref2 = await diffCard.locator('a.export-link').filter({ hasText: '导出 HTML 报告' }).getAttribute('href')
      assert(htmlHref2 === `/api/diff/${d2.id}/export?format=html`, 'FAIL HTML 导出链接应正确')
      const h2 = await fetch(BASE + htmlHref2)
      assert(h2.status === 200, 'FAIL 导出 HTML 应 200')
      const html2 = await h2.text()
      for (const kw of ['FAIL', '键唯一性检查', '键差集', '字段差异', '聚合对拍']) {
        assert(html2.includes(kw), `HTML 导出应包含「${kw}」`)
      }
      const j2 = await fetch(BASE + `/api/diff/${d2.id}/export?format=json`)
      assert(j2.status === 200 && (await j2.json()).status === 'FAIL', 'FAIL 导出 JSON 应可用')

      await waitNoMessages(page)
      await diffCard.locator('.result-head').evaluate((el) => el.scrollIntoView({ block: 'start' }))
      await page.evaluate(() => window.scrollBy(0, -104))
      await shot('07_diff_result.jpg')

      // 历史回看
      const histCard = page.locator('.el-card').filter({ hasText: '对拍历史' }).first()
      await histCard.scrollIntoViewIfNeeded()
      await histCard.locator('.el-table__body tbody tr').first().waitFor({ state: 'visible' })
      const passRow = histCard.locator('.el-table__body tbody tr').filter({ hasText: '问数答案基线对拍（QA vs CSV）' }).first()
      const { data: detail1 } = await waitResponseRe(
        page,
        'GET',
        new RegExp(`^/api/diff/${d1.id}$`),
        () => passRow.getByRole('button', { name: '查看结果', exact: true }).click(),
      )
      assert(detail1.status === 'PASS', '历史回看应加载 PASS 任务详情')
      await page.waitForFunction(
        (id) => {
          const el = document.querySelector('.result-head')
          return el && el.textContent && el.textContent.includes(`#${id}`)
        },
        d1.id,
        { timeout: 10000 },
      )
      const headText = await page.locator('.result-head').innerText()
      assert(headText.includes('PASS 通过'), '回看 PASS 结果应显示 PASS 通过')
      info(`对拍实测：#${d1.id} PASS（9 vs 9） · #${d2.id} FAIL（9 vs 3，A\\B 7，B\\A 1，字段差 2 行，聚合差 1 项）`)
    })

    // =====================================================================
    // 8. 验收项：安全护栏、设置页、口径版本/回滚
    // =====================================================================
    step('8. 验收硬指标：安全护栏（非 SELECT/多语句/DDL/注释/超时/max_rows）+ 设置页往返 + 口径版本/回滚')
    await run('对拍页输入 DROP TABLE → 只读 SQL 护栏拦截并给出中文错误提示', async () => {
      await nav(page, '对拍', '#/diff')
      const sideA = page.locator('.side-box').filter({ hasText: 'A 侧来源' }).first()
      await sideA.locator('textarea[placeholder*="单条只读 SELECT"]').fill('DROP TABLE cases')
      expectApiError('/api/diff/run', 400)
      const { status, data } = await waitApi(page, 'POST', '/api/diff/run', () =>
        page.getByRole('button', { name: '开始对拍', exact: true }).click(),
      )
      assert(status === 400 && data.code === 'SQL_NOT_ALLOWED', `应被护栏拦截 400 SQL_NOT_ALLOWED（实际 ${status} ${data.code}）`)
      assert(String(data.message).includes('只读 SQL 护栏'), '应返回中文护栏说明')
      await page.locator('.el-message').filter({ hasText: '只读 SQL 护栏' }).first().waitFor({ state: 'visible' })
    })

    await run('API 护栏：多语句/DDL/注释 100% SQL_NOT_ALLOWED；1s 超时生效 SQL_TIMEOUT；max_rows=5 截断生效', async () => {
      const cases = [
        ['SELECT 1; DROP TABLE cases', '多语句'],
        ['CREATE TABLE evil(a INT)', 'DDL CREATE'],
        ["INSERT INTO cases(case_id) VALUES ('x')", 'DML INSERT'],
        ['SELECT 1 -- 注释绕过', '注释'],
        ['SELECT 1 /* 块注释 */', '块注释'],
      ]
      for (const [sql, label] of cases) {
        const r = await api('/api/diff/run', {
          method: 'POST',
          body: {
            name: `护栏-${label}`,
            side_a: { type: 'sql', sql },
            side_b: { type: 'inline', columns: ['a'], rows: [[1]] },
            keys: ['a'],
          },
        })
        assert(r.status === 400 && r.data.code === 'SQL_NOT_ALLOWED', `${label} 应返回 400 SQL_NOT_ALLOWED（实际 ${r.status} ${r.data.code}）`)
      }
      // 超时
      const s1 = await api('/api/settings', { method: 'PUT', body: { guardrails: { query_timeout_s: 1 } } })
      assert(s1.status === 200, '设置 query_timeout_s=1 应成功')
      const t0 = Date.now()
      const tr = await api('/api/diff/run', {
        method: 'POST',
        body: {
          name: '护栏-超时',
          side_a: { type: 'sql', sql: 'SELECT COUNT(*) AS n FROM range(200000) a, range(200000) b' },
          side_b: { type: 'inline', columns: ['n'], rows: [[1]] },
          keys: ['n'],
        },
      })
      const elapsed = Date.now() - t0
      assert(tr.status === 400 && tr.data.code === 'SQL_TIMEOUT', `超时应返回 400 SQL_TIMEOUT（实际 ${tr.status} ${tr.data.code}）`)
      assert(elapsed < 8000, `超时应在数秒内中止（实际 ${elapsed}ms）`)
      await api('/api/settings', { method: 'PUT', body: { guardrails: { query_timeout_s: 15 } } })
      // max_rows 截断
      const s2 = await api('/api/settings', { method: 'PUT', body: { guardrails: { max_rows: 5 } } })
      assert(s2.status === 200, '设置 max_rows=5 应成功')
      const ask = await api('/api/nlq/ask', { method: 'POST', body: { question: '上个月各区县的办件量是多少？' } })
      assert(ask.status === 200, 'max_rows 场景提问应成功')
      const a = ask.data
      assert(a.table.row_count === 5 && a.table.rows.length === 5, `max_rows=5 应截断为 5 行（实际 ${a.table.row_count}）`)
      assert(a.table.truncated === true && a.validation.max_rows_applied === true, '应标记 truncated/max_rows_applied')
      assert(a.warnings.some((w) => w.includes('max_rows=5')), 'warning 应说明按 max_rows=5 截断')
      await api('/api/settings', { method: 'PUT', body: { guardrails: { max_rows: 1000 } } })
      const finalGuard = await api('/api/settings')
      assert(
        finalGuard.data.guardrails.query_timeout_s === 15 && finalGuard.data.guardrails.max_rows === 1000,
        '护栏设置应已还原 15s/1000 行',
      )
      info(`护栏实测：5 类非法 SQL 全部拦截；超时 ${elapsed}ms 中止；max_rows=5 截断生效并已还原`)
    })

    await run('设置页：provider=none 往返；切到 ollama 保存（base_url 自动补全）→ 恢复 none', async () => {
      await nav(page, '设置', '#/settings')
      await page.getByText('LLM 配置', { exact: true }).first().waitFor({ state: 'visible' })
      assert((await page.locator('.layout-main').innerText()).includes('当前 provider：none'), '当前 provider 应为 none')
      const providerCards = page.locator('.provider-card')
      assert((await providerCards.count()) === 3, '应提供 3 个 provider 选项卡片（none / openai_compatible / ollama）')
      await providerCards.filter({ hasText: '本地 Ollama' }).click()
      await page.locator('input[placeholder*="模型名"]').fill('qwen2.5:7b')
      const { status: os1, data: sOllama } = await waitApi(page, 'PUT', '/api/settings', () =>
        page.getByRole('button', { name: '保存设置', exact: true }).click(),
      )
      assert(os1 === 200, '保存 ollama 设置应 200')
      assert(sOllama.llm.provider === 'ollama' && sOllama.llm.model === 'qwen2.5:7b', 'provider/model 应保存')
      assert(sOllama.llm.base_url === 'http://127.0.0.1:11434', 'ollama base_url 为空应自动补全默认地址')
      assert(!('api_key' in sOllama.llm), '响应不得回传 api_key 明文')
      await page.locator('.el-message').filter({ hasText: '设置已保存' }).first().waitFor({ state: 'visible' })
      await page.waitForTimeout(250)
      assert((await page.locator('.layout-main').innerText()).includes('当前 provider：ollama'), '页面应显示 provider=ollama')

      await providerCards.filter({ hasText: '不接模型' }).click()
      await page.locator('input[placeholder*="模型名"]').fill('')
      const { status: os2, data: sNone } = await waitApi(page, 'PUT', '/api/settings', () =>
        page.getByRole('button', { name: '保存设置', exact: true }).click(),
      )
      assert(os2 === 200 && sNone.llm.provider === 'none' && sNone.llm.model === '', '应恢复 provider=none')
      const getS = await api('/api/settings')
      assert(getS.data.llm.provider === 'none', 'GET /api/settings 应为 none')
      info('设置页实测：none → ollama（base_url 自动补全）→ none 往返成功，明文 api_key 不回传')
    })

    await run('口径版本/回滚：导入口径编辑生成 v2；详情抽屉回滚到 v1 生成 v3（回滚不删历史）', async () => {
      await nav(page, '口径中心', '#/metrics')
      const metricsTable = page.locator('.el-table').first()
      await page.locator('.el-table__body tbody tr').filter({ hasText: '专项超期办件月报' }).first().waitFor({ state: 'visible' })
      const row = await findRowByCellText(page, metricsTable.locator('.el-table__body tbody tr'), '专项超期办件月报', 0)
      assert(!!row, '应找到导入的口径行')
      await row.getByRole('button', { name: '编辑', exact: true }).click()
      const editDialog = dialogByTitle(page, `编辑口径 · ${importedMetricId}`)
      await editDialog.waitFor({ state: 'visible' })
      await editDialog.locator('input[placeholder*="不填默认：更新口径"]').fill('v2：补充口径说明')
      const { status: ps, data: m2 } = await waitApi(page, 'PUT', `/api/metrics/${importedMetricId}`, () =>
        editDialog.getByRole('button', { name: '保存（生成新版本）', exact: true }).click(),
      )
      assert(ps === 200 && m2.version === 2, `编辑应生成 v2（实际 ${m2.version}）`)
      await editDialog.waitFor({ state: 'hidden' })

      const row2 = await findRowByCellText(page, metricsTable.locator('.el-table__body tbody tr'), '专项超期办件月报', 0)
      await row2.getByRole('button', { name: '详情', exact: true }).click()
      const drawer = page.locator('.el-drawer:visible').last()
      await drawer.waitFor({ state: 'visible', timeout: 10000 })
      const versionsTable = drawer.locator('.el-table').last()
      await versionsTable.locator('.el-table__body tbody tr').first().waitFor({ state: 'visible' })
      const verRows = versionsTable.locator('.el-table__body tbody tr')
      assert((await verRows.count()) === 2, `版本历史应有 2 个版本（实际 ${await verRows.count()}）`)
      const v1Row = verRows
        .filter({ has: page.locator('.el-tag', { hasText: /^v1$/ }) })
        .first()
      await v1Row.getByRole('button', { name: '回滚', exact: true }).click()
      const confirmBox = page.locator('.el-message-box:visible').last()
      await confirmBox.waitFor({ state: 'visible' })
      const { status: rb, data: m3 } = await waitApi(page, 'POST', `/api/metrics/${importedMetricId}/rollback`, () =>
        confirmBox.getByRole('button', { name: '确认回滚', exact: true }).click(),
      )
      assert(rb === 200 && m3.version === 3, `回滚应生成 v3（实际 ${m3.version}）`)
      assert(m3.change_note === '回滚至 v1', `回滚版本说明应为 回滚至 v1（实际 ${m3.change_note}）`)
      await page.waitForTimeout(500)
      const drawerText = await drawer.innerText()
      assert(drawerText.includes('v3') && drawerText.includes('v1'), '抽屉应显示 v3 与 v1 历史')
      const versions = await api(`/api/metrics/${importedMetricId}/versions`)
      assert(versions.data.total === 3, '版本历史应保留 3 个版本（回滚不删历史）')
      const closeBtn = drawer.locator('.el-drawer__close-btn')
      if (await closeBtn.isVisible().catch(() => false)) await closeBtn.click()
      info(`版本实测：${importedMetricId} v1 → v2 → 回滚为 v3（change_note=回滚至 v1，共 3 个版本）`)
    })

    // =====================================================================
    // 9. 概览示例问题 → AI 问数自动带入提问（体验引导闭环）
    // =====================================================================
    step('9. 概览示例问题：点击跳转 AI 问数并自动带入提问')
    await run('概览页点击示例问题 → 跳转 /nlq?q=... 并自动提问；完成后概览对应步骤打勾', async () => {
      await nav(page, '概览', '#/home')
      const nlqStep = page.locator('.guide-step[data-step="nlq"]')
      await nlqStep.waitFor({ state: 'visible' })
      const exampleBtn = nlqStep.locator('.example-btn').first()
      await exampleBtn.waitFor({ state: 'visible' })
      const q = (await exampleBtn.innerText()).trim()
      const { status, data } = await waitApi(page, 'POST', '/api/nlq/ask', () => exampleBtn.click())
      assert(status === 200, `示例问题自动提问应返回 200（实际 ${status}）`)
      await page.waitForFunction(() => window.location.hash.startsWith('#/nlq'), null, { timeout: 10000 })
      assert(data.question === q, `自动提问的问句应与示例一致（实际 ${data.question}）`)
      assert(data.answer_type === 'answer' && data.table?.row_count === 9, '示例问题应返回 9 行问数答案')
      await page.locator('.answer-question').filter({ hasText: q }).first().waitFor({ state: 'visible', timeout: 15000 })
      assert(
        (await page.locator('textarea[placeholder*="请输入中文问题"]').inputValue()) === q,
        '问数输入框应自动带入示例问题',
      )

      await nav(page, '概览', '#/home')
      await page.waitForFunction(
        () => document.querySelector('.guide-step[data-step="nlq"]')?.classList.contains('is-done'),
        null,
        { timeout: 10000 },
      )
      const progressText = (await page.locator('.guide-progress-text').innerText()).replace(/\s+/g, ' ')
      assert(progressText.includes('5 / 5'), `走完全部步骤后进度应为 5 / 5（实际 ${progressText}）`)
      info(`示例问题「${q}」→ 自动提问成功；概览 5 步全部完成`)
    })

    // =====================================================================
    // 10. 收尾检查
    // =====================================================================
    step('10. 收尾检查')
    await run('页面无 JS 异常、无意外 API 错误、演示库未被改动', async () => {
      assert(pageErrors.length === 0, `页面不应有未捕获异常：${pageErrors.join(' | ')}`)
      assert(consoleErrors.length === 0, `控制台不应有非预期错误：${consoleErrors.slice(0, 3).join(' | ')}`)
      assert(unexpectedApiErrors.length === 0, `不应有意外 API 错误：${unexpectedApiErrors.join(', ')}`)
      const demoHashAfter = spawnSync(
        'certutil',
        ['-hashfile', path.join(DATA_DIR, 'demo.duckdb'), 'SHA256'],
        { encoding: 'utf8' },
      ).stdout.trim()
      assert(demoHashBefore === demoHashAfter, 'data/demo.duckdb 在 E2E 期间不应被改动')
      info('无页面异常、无意外 API 错误、data/demo.duckdb 哈希未变化')
    })
  } finally {
    try {
      if (browser) await browser.close()
    } catch {
      /* ignore */
    }
    try {
      if (serverProc && serverProc.pid) killTree(serverProc.pid)
      // 兜底：按端口清理由本脚本启动的残留监听
      if (await isPortOpen(PORT)) {
        for (const pid of listenerPids(PORT)) killTree(pid)
      }
      await waitPortClosed(PORT, 8000)
    } catch {
      /* ignore */
    }
    try {
      fs.closeSync(serverOut)
      fs.closeSync(serverErr)
    } catch {
      /* ignore */
    }
    if (process.env.E2E_KEEP_DATA === '1') {
      console.log(`\n临时元数据库目录已保留：${tmpDir}`)
    } else {
      try {
        fs.rmSync(tmpDir, { recursive: true, force: true })
      } catch {
        /* ignore */
      }
    }
  }
}

main()
  .then(async () => {
    const stillOpen = await isPortOpen(PORT)
    console.log('\n============================================================')
    console.log(`E2E 结果：${passedCount} 项通过，${failedCount} 项失败`)
    for (const r of results) console.log(`  ${r.pass ? '✓' : '✗'} ${r.name}`)
    console.log(`端口 ${PORT}：${stillOpen ? '仍在监听（异常）' : '已释放、无残留监听'}`)
    console.log('============================================================')
    process.exit(stillOpen ? 1 : 0)
  })
  .catch(async (err) => {
    console.error(`\n[E2E FAILED] ${err?.message || err}`)
    try {
      const pids = listenerPids(PORT)
      for (const pid of pids) killTree(pid)
    } catch {
      /* ignore */
    }
    process.exit(1)
  })
