#!/usr/bin/env node
/**
 * domains-registry.mjs
 *
 * 从 scripts/compile/domains.yaml（唯一真实来源）生成以下产物：
 *
 * 1. 前端映射：frontend/src/domains/_lazy_map.generated.ts
 *    - DOMAIN_LAZY_MAP: key → React.lazy 工厂
 *    - DOMAIN_LABEL_MAP: key → 降级标签
 *    - DOMAIN_NAV_MAP: key → 侧栏导航项（标签 / 分组 / 顺序）
 *    - DOMAIN_SUGGESTIONS_MAP: key → 空态「试一试」案例（仅含存在
 *      <分包>/recommended-queries.json 的启用域）
 *    - DOMAIN_TONE_MAP: key → 工作台头像域色
 *
 * 2. 后端 manifest 片段：各域 _manifest_generated.py
 *    - 每个域一个文件，bundle.py 的 get_manifest() 直接返回
 *
 * 3. Shell 变量：scripts/compile/out/.domains.env
 *    - PRISMCLAW_BACKEND_PATHS
 *    - 供 Makefile / Dockerfile / build-frontend.sh 使用
 *
 * 用法：
 *   node scripts/compile/domains-registry.mjs
 *   PRISMCLAW_DOMAINS=legal node scripts/compile/domains-registry.mjs
 */

import { readFileSync, writeFileSync, mkdirSync, existsSync, rmSync } from 'node:fs'
import { resolve, dirname } from 'node:path'
import { fileURLToPath } from 'node:url'

const __dirname = dirname(fileURLToPath(import.meta.url))
const PROJECT_ROOT = resolve(__dirname, '../..')

// ── 前端入口约定 ──
// 所有域的前端工作台入口路径与导出名完全一致，只有分包目录不同。
// 因此不再在 domains.yaml 里逐域声明 lazy_import / lazy_export ——
// 由约定推导，并在编译期校验文件存在，路径写错同样会在这里失败。

const FRONTEND_ENTRY_FILE = 'WorkbenchPage.tsx'
const FRONTEND_ENTRY_EXPORT = 'WorkbenchPage'

function frontendPackageDir(domain) {
  return resolve(PROJECT_ROOT, 'frontend', domain.frontend_path || `subpackages/${domain.key}`)
}

/**
 * 前端分包内的模块路径 → Vite 别名路径。
 * `@domains` 指向 frontend/subpackages，因此要把 frontend_path 的前缀剥掉，
 * 避免 `frontend_path` 与域名不一致时推导出错误路径。
 */
function frontendAlias(domain, relativeFile) {
  const raw = (domain.frontend_path || `subpackages/${domain.key}`).replace(/\\/g, '/')
  const inner = raw.replace(/^\.?\/?subpackages\//, '').replace(/^\/+|\/+$/g, '')
  return `@domains/${inner}/${relativeFile}`
}

function frontendEntryImport(domain) {
  return frontendAlias(domain, FRONTEND_ENTRY_EXPORT)
}

// ── YAML 解析 ──

function parseDomainsYaml(yamlPath) {
  const content = readFileSync(yamlPath, 'utf8')
  const domains = {}
  let currentKey = null
  let currentSection = null  // 'menus' | 'pages' | null
  let listItemIdx = 0

  for (const rawLine of content.split('\n')) {
    // 仅当 # 前为非空白（即注释起始）时才剥离；避免误删引号内的 #（如十六进制颜色 "#185FA5"）
    const line = rawLine.replace(/(?<!\S)#.*$/, '').trimEnd()
    if (!line.trim()) continue

    // domains: 顶层
    if (/^domains\s*:/.test(line)) {
      currentSection = null
      continue
    }

    // 域 key（2空格缩进）
    const domainMatch = line.match(/^  (\w+)\s*:/)
    if (domainMatch) {
      currentKey = domainMatch[1]
      domains[currentKey] = { menus: [], pages: [], tools: [], skills: [] }
      currentSection = null
      listItemIdx = 0
      continue
    }

    if (!currentKey || !domains[currentKey]) continue

    // menus: / pages: 标记
    const sectionMatch = line.match(/^    (menus|pages|tools|skills)\s*:/)
    if (sectionMatch) {
      currentSection = sectionMatch[1]
      listItemIdx = 0
      continue
    }

    // 列表项（6空格 + - ）
    const listMatch = line.match(/^      -\s+/)
    if (listMatch && currentSection) {
      const rest = line.slice(listMatch[0].length).trim()
      // 四种列表段（menus/pages/tools/skills）均 push 新 dict
      if (currentSection === 'menus' || currentSection === 'pages' ||
          currentSection === 'tools' || currentSection === 'skills') {
        domains[currentKey][currentSection].push({})
        listItemIdx = domains[currentKey][currentSection].length - 1
      }
      // 行内 key:value
      const kvMatch = rest.match(/^(\w+)\s*:\s*(.+)/)
      if (kvMatch) {
        const [, prop, value] = kvMatch
        domains[currentKey][currentSection][listItemIdx][prop] = parseValue(value)
      }
      continue
    }

    // 列表项续行（8空格 key:value）
    const contMatch = line.match(/^        (\w+)\s*:\s*(.+)/)
    if (contMatch && currentSection && listItemIdx >= 0) {
      const [, prop, value] = contMatch
      domains[currentKey][currentSection][listItemIdx][prop] = parseValue(value)
      continue
    }

    // 域属性（4空格缩进）
    const propMatch = line.match(/^    (\w+)\s*:\s*(.+)/)
    if (propMatch) {
      const [, prop, value] = propMatch
      if (prop !== 'menus' && prop !== 'pages') {
        domains[currentKey][prop] = parseValue(value)
      }
    }
  }

  return domains
}

function parseValue(raw) {
  const v = raw.trim()
  if (v === 'true') return true
  if (v === 'false') return false
  if (/^["']/.test(v)) return v.slice(1, -1)
  if (/^\d+$/.test(v)) return Number(v)
  return v
}

// ── 环境变量覆盖 ──

function applyEnvOverride(domains) {
  const envList = process.env.PRISMCLAW_DOMAINS
  if (!envList) return domains

  const enabledKeys = new Set(envList.split(',').map(k => k.trim()).filter(Boolean))
  console.log(`  PRISMCLAW_DOMAINS override: [${[...enabledKeys].join(', ')}]`)

  for (const [key, cfg] of Object.entries(domains)) {
    cfg.enabled = enabledKeys.has(key)
  }
  for (const key of enabledKeys) {
    if (!domains[key]) {
      console.warn(`  ⚠ 域 "${key}" 不在 domains.yaml 中，跳过`)
    }
  }
  return domains
}

// ── 生成前端 _lazy_map.generated.ts ──

function generateLazyMapTs(enabledDomains) {
  const OBJ_DEFAULT = '{ default:'
  const OBJ_DEFAULT_CT = '{ default: ComponentType }'

  // ── 工作台头像域色 ───────────────────────────────────
  // 头像用域标签首字，域色来自 domains.yaml 的域级 tone（唯一真实来源）。
  // 未声明 tone 的域在编译期按 key/label 稳定哈希取一档，新增域零前端改动，
  // 且同一域每次构建颜色不变；首字直接取 label，不需要图标资源。
  const AVATAR_TONES = ['#1F6F6A', '#3F4FA3', '#8A5A16', '#9A3B63', '#4A5D8F', '#5C4AA8']

  function derivedTone(d) {
    const seed = Array.from(`${d.key}:${d.label || ''}`)
      .reduce((hash, ch) => (Math.imul(hash, 31) + ch.codePointAt(0)) >>> 0, 0)
    return AVATAR_TONES[seed % AVATAR_TONES.length]
  }

  const toneEntries = enabledDomains.map((d) => {
    const tone = typeof d.tone === 'string' && /^#[0-9A-Fa-f]{6}$/.test(d.tone.trim())
      ? d.tone.trim()
      : derivedTone(d)
    return `  ${d.key}: '${tone}',`
  })

  // 域菜单图标：资源归属业务域（subpackages/<域>/...），构建期以 ?url 引入并哈希。
  // 只读 icon_asset（前端资源），icon 是写入后端 manifest 的逻辑名，两者互不替代。
  // 不放 core/public —— 那是核心目录，按域名组织会形成核心对业务域的反向依赖。
  const navIconImports = []
  const navIconVar = new Map()
  enabledDomains.forEach((d, di) => {
    d.menus.forEach((m, mi) => {
      if (!m.icon_asset) return
      const name = `_navIcon${di}_${mi}`
      navIconImports.push(`import ${name} from '${frontendAlias(d, m.icon_asset)}?url'`)
      navIconVar.set(`${d.key}:${m.key}`, name)
    })
  })

  // 空态「试一试」案例：<前端分包>/recommended-queries.json 是域分包的标准组成，
  // 存在即加载、不存在即跳过（运行时回落默认池），不需要在 domains.yaml 声明。
  // 只有生成 import 的域才会被打进产物，禁用域或无案例域不会留下任何体积。
  const suggestionImports = []
  const suggestionVar = new Map()
  enabledDomains.forEach((d) => {
    const fePath = frontendPackageDir(d)
    if (!existsSync(resolve(fePath, 'recommended-queries.json'))) return
    const name = `_suggestions_${d.key}`
    suggestionImports.push(`import ${name} from '${frontendAlias(d, 'recommended-queries.json')}'`)
    suggestionVar.set(d.key, name)
  })

  const lines = [
    '/**',
    ' * 自动生成 — 由 scripts/compile/domains-registry.mjs 从 domains.yaml 生成',
    ` * 启用域: [${enabledDomains.map(d => d.key).join(', ')}]`,
    ' * ⚠ 请勿手动修改！',
    ' */',
    '',
    "import type { ComponentType } from 'react'",
    ...(navIconImports.length ? ['', ...navIconImports] : []),
    ...(suggestionImports.length ? ['', ...suggestionImports] : []),
    '',
    '// React.lazy 工厂类型（抽成别名避免 IDE 语言注入误报解构）',
    'type DomainLazyFactory = () => Promise<' + OBJ_DEFAULT_CT + '>',
    '',
    '// 域懒加载映射 — key → React.lazy 工厂',
    'export const DOMAIN_LAZY_MAP: Record<string, DomainLazyFactory> = {',
  ]
  for (const d of enabledDomains) {
    lines.push("  " + d.key + ": () => import('" + frontendEntryImport(d) + "').then(m => (" + OBJ_DEFAULT + " m." + FRONTEND_ENTRY_EXPORT + " })),")
  }
  lines.push('}')
  lines.push('')

  // 降级标签
  lines.push('// 域降级标签 — 前端离线场景的标签备用')
  lines.push('export const DOMAIN_LABEL_MAP: Record<string, string> = {')
  for (const d of enabledDomains) {
    lines.push(`  ${d.key}: '${d.label}',`)
  }
  lines.push('}')
  lines.push('')

  // 工作台头像域色 —— 每个启用域必有条目（缺省值在编译期补齐），前端不做运行时兜底
  lines.push('// 工作台头像域色 — 来自 domains.yaml，未声明的域由编译器派生')
  lines.push('export const DOMAIN_TONE_MAP: Record<string, string> = {')
  lines.push(...toneEntries)
  lines.push('}')
  lines.push('')

  // 域左侧栏导航项 —— 分组标签 + 顺序 + 图标均来自 domains.yaml，核心侧栏据此平铺渲染
  lines.push('// 域左侧栏导航项 — 顺序 / 分组 / 图标来自 domains.yaml（核心侧栏平铺渲染）')
  lines.push('export const DOMAIN_NAV_MAP: Record<string, { key: string; label: string; group: string; icon: string }[]> = {')
  for (const d of enabledDomains) {
    lines.push(`  ${d.key}: [`)
    for (const m of d.menus) {
      const iconExpr = navIconVar.get(`${d.key}:${m.key}`) || "''"
      lines.push(`    { group: '${m.group || ''}', icon: ${iconExpr}, key: '${m.key}', label: '${m.label}' },`)
    }
    lines.push('  ],')
  }
  lines.push('}')
  lines.push('')

  // 空态「试一试」案例 —— 仅包含存在 recommended-queries.json 的启用域。
  // 类型写在这里而不是反向 import src/：生成产物不应依赖业务代码。
  lines.push('// 空态「试一试」案例结构')
  lines.push('export interface DomainSuggestionItem { title?: string; prompt: string; expertId?: string; skillIds?: string[] }')
  lines.push('export interface DomainSuggestionGroup { title: string; items: DomainSuggestionItem[] }')
  lines.push('')
  lines.push('// 空态「试一试」案例 — 仅含配置了 recommended-queries.json 的启用域；查不到即回落默认池')
  lines.push('export const DOMAIN_SUGGESTIONS_MAP: Record<string, DomainSuggestionGroup[]> = {')
  for (const d of enabledDomains) {
    const name = suggestionVar.get(d.key)
    if (!name) continue
    lines.push(`  ${d.key}: ${name}.groups,`)
  }
  lines.push('}')
  lines.push('')

  return lines.join('\n')
}

// ── 生成后端 _manifest.generated.py ──

function generateManifestPy(domain) {
  const menusLines = domain.menus.map(m =>
    `        MenuEntry(key="${m.key}", label="${m.label}", icon="${m.icon || ''}", parent="${m.parent || ''}", group="${m.group || ''}"),`
  )
  const pagesLines = domain.pages.map(p =>
    `        PageEntry(key="${p.key}", path="${p.path}", js_asset="${p.js_asset || ''}", css_asset="${p.css_asset || ''}"),`
  )

  // 能走到生成阶段的域都已通过主流程校验；这里再守一道，避免非法值被静默丢弃。
  const dataMaxBytes = domain.workbench_data_max_bytes
  const dataMaxBytesLine =
    Number.isInteger(dataMaxBytes) && dataMaxBytes > 0
      ? [`    workbench_data_max_bytes=${dataMaxBytes},`]
      : []

  return [
    '"""自动生成 — 由 scripts/compile/domains-registry.mjs 从 domains.yaml 生成。',
    `域: ${domain.key} | ⚠ 请勿手动修改！"""`,
    '',
    `from prismclaw.schema.services.domain import DomainManifest, MenuEntry${
      pagesLines.length > 0 ? ', PageEntry' : ''
    }`,
    '',
    'MANIFEST = DomainManifest(',
    `    key="${domain.key}",`,
    `    label="${domain.label}",`,
    `    icon="${domain.icon || ''}",`,
    `    path="${domain.path || ''}",`,
    `    menus=[`,
    ...menusLines,
    '    ],',
    `    pages=[`,
    ...pagesLines,
    '    ],',
    ...dataMaxBytesLine,
    ')',
    '',
  ].join('\n')
}

// ── 主流程 ──

function main() {
  const yamlPath = resolve(__dirname, 'domains.yaml')

  console.log('🔍 Reading domain config:', yamlPath)
  if (!existsSync(yamlPath)) {
    console.error('✗ scripts/compile/domains.yaml not found')
    process.exit(1)
  }

  let domains = parseDomainsYaml(yamlPath)
  domains = applyEnvOverride(domains)

  const enabledDomains = Object.entries(domains)
    .filter(([, cfg]) => cfg.enabled)
    .map(([key, cfg]) => ({ key, ...cfg }))

  console.log(`✓ Enabled domains: [${enabledDomains.map(d => d.key).join(', ')}]`)

  // 校验前端分包目录、工作台入口与域 pyproject.toml
  const errors = []
  for (const d of enabledDomains) {
    const fePath = frontendPackageDir(d)
    if (!existsSync(fePath)) {
      errors.push(`域 "${d.key}" 前端分包不存在: ${fePath}`)
    } else if (!existsSync(resolve(fePath, FRONTEND_ENTRY_FILE))) {
      // 入口路径已改为约定推导（不再逐域声明），因此必须在这里硬校验：
      // 缺少入口会让生成的 DOMAIN_LAZY_MAP 在运行时动态导入失败，报错信息极难定位。
      errors.push(
        `域 "${d.key}" 缺少工作台入口: ${resolve(fePath, FRONTEND_ENTRY_FILE)}\n` +
        `    约定：入口文件固定为 ${FRONTEND_ENTRY_FILE}，导出名固定为 ${FRONTEND_ENTRY_EXPORT}`
      )
    }
    const backendDir = resolve(PROJECT_ROOT, d.backend_path || `backend/src/prismclaw_${d.key}`)
    const pyprojectPath = resolve(backendDir, 'pyproject.toml')
    if (!existsSync(pyprojectPath)) {
      errors.push(
        `域 "${d.key}" 缺少 pyproject.toml: ${pyprojectPath}\n` +
        `    域必须有自己的 pyproject.toml 声明 [project.entry-points."prismclaw.domains"]`
      )
    }
    // workbench_data_max_bytes 是核心信封 data 体积守卫的按域覆盖（字节，正整数）；
    // 字符串 / 布尔 / 小数 / 非正数都会在运行时让阈值比较语义错误，必须在编译期失败而非静默回落。
    const dataMaxBytes = d.workbench_data_max_bytes
    if (dataMaxBytes !== undefined && !(Number.isInteger(dataMaxBytes) && dataMaxBytes > 0)) {
      errors.push(
        `域 "${d.key}" 的 workbench_data_max_bytes 必须是正整数（字节），实际: ${JSON.stringify(dataMaxBytes)}`,
      )
    }
  }
  if (errors.length) {
    console.error('\n✗ 域配置校验失败:')
    for (const message of errors) console.error('  - ' + message)
    process.exit(1)
  }

  // ── 产物 1: 前端懒加载映射 ──
  const tsOutputPath = resolve(PROJECT_ROOT, 'frontend/src/domains/_lazy_map.generated.ts')
  mkdirSync(dirname(tsOutputPath), { recursive: true })
  writeFileSync(tsOutputPath, generateLazyMapTs(enabledDomains), 'utf8')
  console.log('✓ [前端] Generated:', tsOutputPath)

  // ── 产物 2: 后端 manifest 片段（每个域一个文件） ──
  for (const d of enabledDomains) {
    const backendDir = resolve(PROJECT_ROOT, d.backend_path)
    if (!existsSync(backendDir)) {
      console.warn(`  ⚠ 域 "${d.key}" 后端目录不存在: ${backendDir}，跳过 manifest 生成`)
      continue
    }
    const pyOutputPath = resolve(backendDir, '_manifest_generated.py')
    writeFileSync(pyOutputPath, generateManifestPy(d), 'utf8')
    console.log(`✓ [后端] Generated: ${d.key}/_manifest_generated.py`)
  }

  // ── 产物 2b: 清理禁用域的残留 manifest（只写不删会让禁用域借尸还魂） ──
  for (const [key, cfg] of Object.entries(domains)) {
    if (cfg.enabled) continue
    const backendDir = resolve(PROJECT_ROOT, cfg.backend_path || `backend/src/prismclaw_${key}`)
    const staleManifest = resolve(backendDir, '_manifest_generated.py')
    if (existsSync(staleManifest)) {
      rmSync(staleManifest)
      console.log(`✓ [后端] Removed stale manifest: ${key}/_manifest_generated.py`)
    }
  }

  // ── 产物 3: Shell 变量 ──
  const backendPaths = enabledDomains
    .map(d => d.backend_path || `backend/src/prismclaw_${d.key}`)
  const envPath = resolve(__dirname, 'out/.domains.env')
  mkdirSync(dirname(envPath), { recursive: true })
  const envLines = [
    '# 自动生成 — 由 scripts/compile/domains-registry.mjs 生成',
    `PRISMCLAW_BACKEND_PATHS="${backendPaths.join(',')}"`,
  ]
  writeFileSync(envPath, envLines.join('\n') + '\n', 'utf8')
  console.log('✓ [部署] Generated:', envPath)

  console.log(`\n  ${enabledDomains.length} domain(s) → 3 categories of artifacts generated`)
}

main()