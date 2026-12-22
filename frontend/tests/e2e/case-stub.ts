import type { Page } from '@playwright/test'

/**
 * 案件看板 e2e 的桩 API（与 workspace-delete-confirm.spec.ts 同款 page.route 方式）。
 *
 * 覆盖 legal 案件看板接口 + 核心 workspaces/sessions/skills/files/outbox，其余 `/api/**`
 * 一律回 `{}`（域注册表拿到非数组时按本地全量注册降级）。
 */

export const CASE_ID = 'case-1234abcd'
export const CASE_NAME = '测试案件服务合同纠纷'

/**
 * §5.6 持有技能桩清单（与 subpackages/legal/src/data/expert.ts 的
 * TASK_SKILL_HOLDINGS 同源；路由契约测试对真实专家包做权威校验，此处只保证
 * handoff 的 /api/skills 平铺可用性校验通过——非空 skillIds 缺项会取消交接）。
 * 按 owner 分包回包，形状与真实端点及 auto-send.spec 桩一致。
 */
const STUB_SKILL_IDS = [
  'family-team:lit-build-evidence-list',
  'contract-dispute-team:lit-build-evidence-list',
  'labor-dispute-team:lit-build-evidence-list',
  'legal-document:lit-build-evidence-list',
  'construction:lit-build-evidence-list',
  'criminal-defense:lit-build-evidence-list',
  'equity-dispute:lit-build-evidence-list',
  'personal-injury:lit-build-evidence-list',
  'traffic-accident:lit-build-evidence-list',
  'family-team:lit-analyze-claim-basis',
  'contract-dispute-team:lit-analyze-claim-basis',
  'construction:lit-analyze-claim-basis',
  'equity-dispute:lit-analyze-claim-basis',
  'family-team:lit-build-timeline',
  'personal-injury:lit-build-timeline',
  'traffic-accident:lit-build-timeline',
  'family-team:lit-cross-examination',
  'criminal-defense:lit-cross-examination',
  'personal-injury:lit-cross-examination',
  'traffic-accident:lit-cross-examination',
]

export interface CaseDetailFixture {
  schemaVersion: number
  id: string
  domain: string
  name: string
  status: string
  owner: string
  createdAt: string
  updatedAt: string
  archivedAt: string | null
  data: Record<string, any>
  derived: { counts: Record<string, number> }
}

export function makeDetail(): CaseDetailFixture {
  const detail: CaseDetailFixture = {
    schemaVersion: 1,
    id: CASE_ID,
    domain: 'legal',
    name: CASE_NAME,
    status: 'active',
    owner: 'e2e-user',
    createdAt: '2026-12-20 10:00:00',
    updatedAt: '2026-12-20 11:00:00',
    archivedAt: null,
    data: {
      schemaVersion: 1,
      cause: '服务合同纠纷',
      caseNo: '（2026）沪01民初1号',
      court: '上海市第一中级人民法院',
      partyRole: '原告',
      client: '合成委托人 A',
      parties: [{ name: '乙公司', role: '被告' }],
      stage: '一审',
      stageStatus: 'active',
      claimAmount: '120 万元',
      // v9.3 概述 15 字段补齐的 6 项（空串 = 未填）
      executionCaseNo: '',
      caseType: '家事',
      filingDate: '2026-01-20',
      expectedCloseDate: '',
      remark: '倾向调解',
      judge: '周某',
      timeline: [
        { date: '2026-12-01', event: '双方签约', ref: '', tone: 'normal' },
        { date: '2026-12-05', event: '对方主张逾期交付', ref: 'E001|对方主张 · 待核', tone: 'conflict' },
      ],
      deadlines: [{ id: 'D1', due: '2026-12-25 14:00', title: '开庭', status: '待办' }],
      workLogs: [{ date: '2026-12-18', text: '接收委托人材料' }],
      todos: [],
      materials: [
        {
          id: 'M001',
          path: 'materials/合同/服务合同.pdf',
          folder: '合同',
          source: '导入',
          receivedAt: '2026-12-20 10:00:00',
          note: '',
          status: 'pending',
          duplicateOf: null,
          importance: null,
          category: null,
          stance: null,
          submitStage: null,
          file: { exists: true, size: 1024, mtime: '2026-12-20 10:00:00' },
        },
        {
          id: 'M002',
          path: 'materials/往来邮件.pdf',
          folder: '往来',
          source: '导入',
          receivedAt: '2026-12-20 10:05:00',
          note: '',
          status: 'pending',
          duplicateOf: null,
          importance: null,
          category: null,
          stance: null,
          submitStage: null,
          file: { exists: true, size: 2048, mtime: '2026-12-20 10:05:00' },
        },
      ],
      evidencePoints: [
        {
          id: 'E001',
          materialId: 'M001',
          sourcePage: 3,
          kind: 'FACT',
          title: '交付期限约定',
          content: '合同第 3 条约定 30 日内交付',
          provePurpose: '证明对方逾期',
          fact: '逾期交付',
          verifyStatus: '待核',
        },
      ],
      issues: [
        {
          id: 'I1',
          title: '对方是否构成逾期交付',
          claimantView: '合同约定明确，逾期成立',
          opponentView: '交付条件未成就',
          status: '已梳理',
        },
      ],
      issueLinks: [{ issueId: 'I1', evidenceId: 'E001', relation: 'proves' }],
      searches: [],
      runRecords: [
        {
          id: 'R1',
          kind: 'import',
          payload: { registered: 1 },
          createdAt: '2026-12-20 10:00:00',
        },
      ],
    },
    derived: {
      counts: {
        materials: 2,
        evidence: 1,
        issues: 1,
      },
    },
  }
  return detail
}

export interface StubOptions {
  /** 第一次 POST /api/legal/case 返回 500（模拟第③步磁盘满） */
  createCaseFailFirst?: boolean
  /** DELETE /api/workspaces 行为分支 */
  deleteMode?: 'ok' | 'okFalse' | 'partial' | 'running'
  /** 案件状态（归档用） */
  status?: 'active' | 'archived'
  /** 核心建会话（POST /api/sessions）返回 500 → handoff 走失败终态 */
  sessionCreateFail?: boolean
  /** handoff complete 返回异案 detail（跨案回填污染的校验桩） */
  completeOtherCase?: boolean
}

export interface StubState {
  calls: Record<string, number>
  detail: CaseDetailFixture
  /** 最近一次 POST …/handoff 的请求体（断言 task/title 用）。 */
  lastHandoffBody?: Record<string, any>
  /** 最近一次 PATCH 的 patch 字典（断言数组整体替换/标量字段用）。 */
  lastPatch?: Record<string, any>
  /** 最近一次 POST /api/sessions 的请求体（断言 §5.6 专家绑定用）。 */
  lastSessionBody?: Record<string, any>
  /** 请求/事件顺序（D1 时序断言：legal handoff 必须先于核心建会话）。 */
  order: string[]
  /** v9.3 目录树（fs 权威的桩：与 materials 路径同源维护）。 */
  dirs: string[]
}

export async function stubCaseApi(page: Page, opts: StubOptions = {}): Promise<StubState> {
  const detail = makeDetail()
  if (opts.status) {
    detail.status = opts.status
    detail.archivedAt = opts.status === 'archived' ? '2026-12-20 12:00:00' : null
  }
  const state: StubState = { calls: {}, detail, order: [], dirs: ['合同'] }
  const bump = (key: string) => {
    state.calls[key] = (state.calls[key] ?? 0) + 1
  }

  await page.addInitScript(() => {
    window.localStorage.setItem(
      'prismclaw.auth',
      JSON.stringify({ token: 'e2e-token', userId: 'e2e-user', nickname: '测试用户' }),
    )
  })
  await page.routeWebSocket('**/api/ws', (ws) => {
    setTimeout(() => {
      ws.send(
        JSON.stringify({ type: 'hello', conversation_id: null, seq: 0, ts: Date.now(), data: {} }),
      )
    }, 50)
  })

  await page.route('**/api/**', async (route) => {
    const request = route.request()
    const url = new URL(request.url())
    const path = url.pathname
    const method = request.method()
    const json = (body: unknown, status = 200) =>
      route.fulfill({ status, contentType: 'application/json', body: JSON.stringify(body) })
    const postJson = () => request.postDataJSON() as Record<string, any>

    if (path === '/api/ws') return route.continue()

    /* ── legal 案件看板接口 ─────────────────────────── */

    if (path === '/api/legal/case' && method === 'GET') {
      bump('list')
      const status = url.searchParams.get('status')
      const q = url.searchParams.get('q')
      let items = [
        {
          id: detail.id,
          name: detail.name,
          status: detail.status,
          cause: detail.data.cause,
          stage: detail.data.stage,
          updatedAt: detail.updatedAt,
          counts: detail.derived.counts,
        },
      ]
      if (status) items = items.filter((item) => item.status === status)
      if (q) items = items.filter((item) => item.name.toLowerCase().includes(q.toLowerCase()))
      return json({ items })
    }
    if (path === '/api/legal/case' && method === 'POST') {
      bump('createCase')
      if (opts.createCaseFailFirst && state.calls.createCase === 1) {
        return json({ detail: '磁盘满，元数据未写入' }, 500)
      }
      const body = postJson()
      if (typeof body.name === 'string' && body.name) detail.name = body.name
      // §5.6 新建类别原子写入（前端 select → create body → data.caseType）
      if (typeof body.caseType === 'string' && body.caseType) detail.data.caseType = body.caseType
      return json({ case: detail })
    }
    if (/^\/api\/legal\/case\/[^/]+$/.test(path) && method === 'GET') {
      bump('getCase')
      return json({ case: detail })
    }
    if (/^\/api\/legal\/case\/[^/]+$/.test(path) && method === 'PATCH') {
      bump('patch')
      const body = postJson()
      const patch = (body.patch ?? {}) as Record<string, any>
      state.lastPatch = patch
      if (typeof patch.name === 'string') detail.name = patch.name
      if (typeof patch.stageStatus === 'string') detail.data.stageStatus = patch.stageStatus
      // 标量字段（案件信息编辑；v9.3 概述 15 字段补齐的 6 项一并镜像）
      for (const key of [
        'cause',
        'caseNo',
        'court',
        'partyRole',
        'client',
        'stage',
        'claimAmount',
        'executionCaseNo',
        'caseType',
        'filingDate',
        'expectedCloseDate',
        'remark',
        'judge',
      ]) {
        if (typeof patch[key] === 'string') detail.data[key] = patch[key]
      }
      // 数组按整体替换（与后端 §6.1 语义一致）
      if (Array.isArray(patch.todos)) detail.data.todos = patch.todos
      if (Array.isArray(patch.materials)) {
        detail.data.materials = patch.materials
        detail.derived.counts.materials = patch.materials.length
      }
      if (Array.isArray(patch.searches)) detail.data.searches = patch.searches
      if (Array.isArray(patch.evidencePoints)) {
        detail.data.evidencePoints = patch.evidencePoints
        detail.derived.counts.evidence = patch.evidencePoints.length
      }
      if (Array.isArray(patch.issues)) {
        detail.data.issues = patch.issues
        detail.derived.counts.issues = patch.issues.length
      }
      if (Array.isArray(patch.issueLinks)) detail.data.issueLinks = patch.issueLinks
      if (Array.isArray(patch.deadlines)) detail.data.deadlines = patch.deadlines
      if (Array.isArray(patch.workLogs)) detail.data.workLogs = patch.workLogs
      if (Array.isArray(patch.timeline)) detail.data.timeline = patch.timeline
      if (Array.isArray(patch.parties)) detail.data.parties = patch.parties
      return json({ case: detail })
    }
    if (path.endsWith('/handoff') && method === 'POST') {
      bump('handoff')
      state.order.push('legal-handoff')
      state.lastHandoffBody = postJson()
      return json({ runRecordId: 'R7' })
    }
    if (/\/handoff\/R\d+\/complete$/.test(path) && method === 'POST') {
      bump('complete')
      if (opts.completeOtherCase) {
        // 异案 detail（跨案回填污染校验：前端必须按 caseId 丢弃）
        return json({
          case: { ...detail, id: 'case-deadbeef', name: '异案数据', data: { ...detail.data, cause: '异案案由' } },
        })
      }
      return json({ case: detail })
    }
    if (path.endsWith('/reconcile') && method === 'POST') {
      bump('reconcile')
      const body = postJson() as { uploaded?: Array<{ path: string; originalName: string }> }
      let registered = 0
      for (const up of body.uploaded ?? []) {
        const list = detail.data.materials as Array<Record<string, any>>
        if (list.some((m) => m.path === up.path)) continue
        registered += 1
        const parts = up.path.split('/')
        list.push({
          id: 'M' + String(list.length + 1).padStart(3, '0'),
          path: up.path,
          folder: parts.length > 2 ? parts[1] : '',
          source: '导入',
          receivedAt: '2026-12-21 10:30:00',
          note: '',
          status: 'pending',
          duplicateOf: null,
          importance: null,
          category: null,
          stance: null,
          submitStage: null,
          file: { exists: true, size: 5, mtime: '2026-12-21T10:30:00' },
        })
      }
      detail.derived.counts.materials = (detail.data.materials as Array<unknown>).length
      return json({
        registered,
        skipped: 0,
        materials: detail.data.materials,
      })
    }
    if (path.endsWith('/archive') && method === 'POST') {
      bump('archive')
      const action = postJson().action as string
      if (action === 'archive') {
        detail.status = 'archived'
        detail.archivedAt = '2026-12-20 12:00:00'
      } else {
        detail.status = 'active'
        detail.archivedAt = null
      }
      return json({ case: detail })
    }

    /* ── v9.3 文件管理（目录树 fs 权威的桩） ── */

    if (path.endsWith('/materials/dirs') && method === 'GET') {
      bump('listDirs')
      return json({ dirs: state.dirs })
    }
    if (path.endsWith('/materials/dirs') && method === 'POST') {
      bump('createDir')
      const dirPath = (postJson().path as string) ?? ''
      if (!dirPath || state.dirs.includes(dirPath)) {
        return json({ detail: `目录已存在：${dirPath}` }, 409)
      }
      state.dirs.push(dirPath)
      state.dirs.sort()
      return json({ dirs: state.dirs })
    }
    if (path.endsWith('/materials/dirs/rename') && method === 'POST') {
      bump('renameDir')
      const body = postJson() as { path: string; name: string }
      if (!state.dirs.includes(body.path)) {
        return json({ detail: `目录不存在：${body.path}` }, 409)
      }
      const parent = body.path.includes('/') ? body.path.slice(0, body.path.lastIndexOf('/')) : ''
      const newPath = parent ? `${parent}/${body.name}` : body.name
      if (state.dirs.includes(newPath)) {
        return json({ detail: `同级已存在：${body.name}` }, 409)
      }
      state.dirs = state.dirs
        .map((item) =>
          item === body.path
            ? newPath
            : item.startsWith(`${body.path}/`)
              ? newPath + item.slice(body.path.length)
              : item,
        )
        .sort()
      const oldPrefix = `materials/${body.path}/`
      for (const m of detail.data.materials as Array<Record<string, any>>) {
        if (typeof m.path === 'string' && m.path.startsWith(oldPrefix)) {
          m.path = `materials/${newPath}/` + m.path.slice(oldPrefix.length)
          const parts = m.path.split('/')
          m.folder = parts.length > 2 ? parts[1] : ''
        }
      }
      return json({ dirs: state.dirs })
    }
    const renameMatch = path.match(/\/materials\/(M\d+)\/rename$/)
    if (renameMatch && method === 'POST') {
      bump('renameFile')
      const target = (detail.data.materials as Array<Record<string, any>>).find(
        (m) => m.id === renameMatch[1],
      )
      if (!target) return json({ detail: '资料不存在' }, 404)
      const name = (postJson().name as string) ?? ''
      const parts = String(target.path).split('/')
      const nextPath = [...parts.slice(0, -1), name].join('/')
      const conflict = (detail.data.materials as Array<Record<string, any>>).some(
        (m) => m.id !== target.id && m.path === nextPath,
      )
      if (conflict) return json({ detail: `同目录已存在同名文件：${name}` }, 409)
      parts[parts.length - 1] = name
      target.path = parts.join('/')
      target.folder = parts.length > 2 ? parts[1] : ''
      return json({ case: detail })
    }
    const moveMatch = path.match(/\/materials\/(M\d+)\/move$/)
    if (moveMatch && method === 'POST') {
      bump('moveFile')
      const target = (detail.data.materials as Array<Record<string, any>>).find(
        (m) => m.id === moveMatch[1],
      )
      if (!target) return json({ detail: '资料不存在' }, 404)
      const dir = (postJson().dir as string) ?? ''
      if (dir && !state.dirs.includes(dir)) {
        return json({ detail: `目标目录不存在：${dir}` }, 409)
      }
      const fileName = String(target.path).split('/').pop()
      const nextPath = dir ? `materials/${dir}/${fileName}` : `materials/${fileName}`
      const conflict = (detail.data.materials as Array<Record<string, any>>).some(
        (m) => m.id !== target.id && m.path === nextPath,
      )
      if (conflict) return json({ detail: `目标目录已存在同名文件：${fileName}` }, 409)
      target.path = nextPath
      const nextParts = nextPath.split('/')
      target.folder = nextParts.length > 2 ? nextParts[1] : ''
      return json({ case: detail })
    }

    /* ── 核心 REST ────────────────────────────────── */

    if (path === '/api/workspaces' && method === 'GET') {
      return json({
        workspaces: [
          { id: 'default', name: '默认工作区' },
          { id: detail.id, name: detail.name },
        ],
      })
    }
    if (path === '/api/workspaces' && method === 'POST') {
      bump('createWorkspace')
      const body = postJson()
      return json({ workspace: { id: body.id, name: body.name, sandbox_tier: 'standard' } }, 201)
    }
    if (path === '/api/workspaces/outbox') {
      return json({
        truncated: false,
        items: [
          {
            workspace_id: detail.id,
            workspace_name: detail.name,
            rel_path: `sessions/s-aaa/outbox/证据目录.md`,
            name: '证据目录.md',
            ext: 'md',
            type: 'document',
            size_bytes: 2048,
            mtime_ms: 1766188800000,
            source_session_id: 's-aaa',
            source_session_title: null,
          },
        ],
      })
    }
    if (/^\/api\/workspaces\/[^/]+$/.test(path)) {
      if (method === 'PATCH') {
        bump('renameWorkspace')
        return json({ workspace: { id: path.split('/').pop(), name: postJson().name } })
      }
      if (method === 'DELETE') {
        bump('delete')
        const mode = opts.deleteMode ?? 'ok'
        if (mode === 'running') return json({ detail: 'workspace has running sessions' }, 409)
        if (mode === 'okFalse') return json({ ok: false, deleted_sessions: 0, failed_sessions: 0 })
        if (mode === 'partial') return json({ ok: true, deleted_sessions: 2, failed_sessions: 1 })
        return json({ ok: true, deleted_sessions: 2, failed_sessions: 0 })
      }
    }
    if (path === '/api/skills' && method === 'GET') {
      bump('skills')
      // 按 owner 分包：核心 useCatalogs 以 expert_name 置 pluginName，
      // prefill 剪枝按 pluginName === expertId，单包会误剪非本包技能。
      const byOwner = new Map<string, Array<{ id: string; name: string; description: string }>>()
      for (const id of STUB_SKILL_IDS) {
        const owner = id.slice(0, id.indexOf(':'))
        const list = byOwner.get(owner) ?? []
        list.push({ id, name: id, description: '' })
        byOwner.set(owner, list)
      }
      return json([...byOwner].map(([expert_name, skills]) => ({ expert_name, skills })))
    }
    if (path === '/api/sessions') {
      if (method === 'POST') state.order.push('core-session-create')
      if (method === 'POST' && opts.sessionCreateFail) return json({ detail: 'session create failed' }, 500)
      // 建会话成功必须回 {session_id, expert_state}——回列表 JSON 会被核心判为
      // missing session_id → 走 failed 终态，消息永不发出（WS 恒空）。
      if (method === 'POST') {
        const body = request.postDataJSON() as { expert_id?: string }
        state.lastSessionBody = body
        // 必须回显请求的 expert_id：恒回 null 会让 validateHandoffExpert
        // 判「指定专家不可用」取消交接（§5.6 绑定链路的桩契约）。
        return json({
          session_id: `web:admin:${detail.id}:s:new`,
          expert_state: { expert_id: body.expert_id ?? null },
        })
      }
      return json({
        items: [
          {
            id: `web:admin:${detail.id}:s:aaa`,
            created_at: '2026-12-20T10:00:00',
            message_count: 4,
            last_interaction_at: '2026-12-20T11:00:00',
            parent_session_id: null,
            title: '分析证据缺口',
            type: 'normal',
          },
          {
            id: `web:admin:${detail.id}:s:bbb`,
            created_at: '2026-12-20T10:30:00',
            message_count: 1,
            last_interaction_at: '2026-12-20T10:40:00',
            parent_session_id: null,
            title: null,
            type: 'normal',
          },
        ],
        has_more: false,
      })
    }
    if (path === '/api/files/upload_project') {
      bump('upload')
      // 回显真实文件名与落点（path query = 上传目标目录，含子目录）。
      // route 的 Request 无 formData()：multipart 体里 filename="…" 即文件名清单。
      const targetPath = url.searchParams.get('path') ?? 'materials'
      const raw = request.postDataBuffer()
      const names = raw
        ? [...raw.toString('utf8').matchAll(/filename="([^"]+)"/g)].map((match) => match[1])
        : []
      return json({
        files: names.map((name) => ({
          original_name: name,
          path: `${targetPath}/${name}`,
          size_bytes: 5,
          mime_type: null,
        })),
        skipped: [],
        session_id: null,
      })
    }
    if (path === '/api/files/list') {
      return json({
        workspace_id: detail.id,
        path: url.searchParams.get('path') ?? '',
        entries: [],
        offset: 0,
        limit: 500,
        has_more: false,
      })
    }
    if (path === '/api/files/search') {
      return json({ workspace_id: detail.id, query: '', matches: [], truncated: false })
    }

    return json({})
  })

  return state
}
