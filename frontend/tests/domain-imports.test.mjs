// 前端域边界检查器（P1-E）：扫描 frontend/subpackages/** 的域源码，
// 机器化拦截域对核心私有面的越界依赖（@/stores、@/context、核心 /api、
// 跨域互引、主题写入、storage 裸键等）。纯文本/正则分析，不依赖构建链，
// `npm run test:domain-imports`（node --test）直接运行。
//
// 检查项：白名单前缀 + 黑名单 a–g，每个检查一条用例；失败信息带 文件:行号 + 修复指引。
import assert from 'node:assert/strict'
import fs from 'node:fs'
import path from 'node:path'
import test from 'node:test'
import { fileURLToPath } from 'node:url'

const FRONTEND_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..')
const SUBPACKAGES_DIR = path.join(FRONTEND_ROOT, 'subpackages')

// ---------------- 基础设施：源码收集 / 注释剔除 / import 提取 ----------------

/** 递归收集 subpackages/** 的域源码（跳过 node_modules）。 */
function collectSources() {
  const files = []
  const walk = (dir) => {
    for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
      if (entry.name === 'node_modules') continue
      const full = path.join(dir, entry.name)
      if (entry.isDirectory()) walk(full)
      else if (/\.(ts|tsx|css)$/.test(entry.name)) files.push(full)
    }
  }
  walk(SUBPACKAGES_DIR)
  return files
    .map((full) => ({
      file: path.relative(FRONTEND_ROOT, full).split(path.sep).join('/'),
      domain: path.relative(SUBPACKAGES_DIR, full).split(path.sep)[0],
      src: fs.readFileSync(full, 'utf8'),
    }))
    .sort((a, b) => (a.file < b.file ? -1 : 1))
}

/**
 * 剔除 // 与注释，字符串/模板字面量内容原样保留。
 * 注释字符替换为空格（换行保留），保证偏移与行号和原文件一致。
 */
function stripComments(src) {
  const out = []
  let i = 0
  const n = src.length
  while (i < n) {
    const ch = src[i]
    const next = src[i + 1]
    if (ch === '/' && next === '/') {
      while (i < n && src[i] !== '\n') {
        out.push(' ')
        i++
      }
      continue
    }
    if (ch === '/' && next === '*') {
      while (i < n && !(src[i] === '*' && src[i + 1] === '/')) {
        out.push(src[i] === '\n' ? '\n' : ' ')
        i++
      }
      if (i < n) {
        out.push(' ', ' ')
        i += 2
      }
      continue
    }
    if (ch === "'" || ch === '"' || ch === '`') {
      const quote = ch
      out.push(ch)
      i++
      while (i < n) {
        if (src[i] === '\\') {
          out.push(src[i], src[i + 1] ?? '')
          i += 2
          continue
        }
        if (src[i] === quote) {
          out.push(quote)
          i++
          break
        }
        if (src[i] === '\n' && quote !== '`') break // 未闭合行内字符串：保守放行
        out.push(src[i])
        i++
      }
      continue
    }
    out.push(ch)
    i++
  }
  return out.join('')
}

function lineOf(src, index) {
  let line = 1
  for (let i = 0; i < index; i++) if (src[i] === '\n') line++
  return line
}

/** 提取静态 import / re-export / 副作用 import / 动态 import() 的模块路径。 */
function findImports(src) {
  const found = []
  const add = (match, specifier, kind) => {
    // 说明符总是位于 match 末尾（紧邻收尾引号）
    const index = match.index + match[0].length - specifier.length - 1
    found.push({ specifier, kind, index, line: lineOf(src, index), span: match[0] })
  }
  for (const m of src.matchAll(/(?:^|[\s;}])(?:import|export)\s[^'"`]*?from\s*['"]([^'"]+)['"]/gm)) {
    add(m, m[1], 'static')
  }
  for (const m of src.matchAll(/(?:^|[\s;}])import\s*['"]([^'"]+)['"]/gm)) {
    add(m, m[1], 'side-effect')
  }
  for (const m of src.matchAll(/import\s*\(\s*['"]([^'"]+)['"]\s*\)/g)) {
    add(m, m[1], 'dynamic')
  }
  return found.sort((a, b) => a.index - b.index)
}

/** 取调用首参的静态字符串（模板只取 ${ 前缀）；非字面量返回 null。 */
function firstArgLiteral(src, openIdx) {
  let i = openIdx + 1
  while (i < src.length && /\s/.test(src[i])) i++
  const quote = src[i]
  if (quote !== "'" && quote !== '"' && quote !== '`') return null
  let text = ''
  let j = i + 1
  while (j < src.length) {
    if (src[j] === '\\') {
      text += src[j + 1] ?? ''
      j += 2
      continue
    }
    if (src[j] === quote) break
    if (quote === '`' && src[j] === '$' && src[j + 1] === '{') break
    if (quote !== '`' && src[j] === '\n') return null
    text += src[j]
    j++
  }
  return text
}

/** 跳过从 i（引号下标）开始的字符串/模板字面量，返回收尾引号之后的下标。 */
function skipQuoted(src, i) {
  const quote = src[i]
  i++
  while (i < src.length) {
    if (src[i] === '\\') {
      i += 2
      continue
    }
    if (src[i] === quote) return i + 1
    if (quote !== '`' && src[i] === '\n') return i
    i++
  }
  return i
}

/** 跳过模板字面量 ${...} 表达式（内部可能含嵌套字符串/模板/花括号）。 */
function skipTemplateExpr(src, i) {
  let depth = 1
  while (i < src.length && depth > 0) {
    const c = src[i]
    if (c === "'" || c === '"') {
      i = skipQuoted(src, i)
      continue
    }
    if (c === '`') {
      i = skipTemplate(src, i)
      continue
    }
    if (c === '{') depth++
    else if (c === '}') depth--
    i++
  }
  return i
}

/** 跳过从 i（反引号下标）开始的模板字面量，返回收尾反引号之后的下标。 */
function skipTemplate(src, i) {
  i++
  while (i < src.length) {
    if (src[i] === '\\') {
      i += 2
      continue
    }
    if (src[i] === '`') return i + 1
    if (src[i] === '$' && src[i + 1] === '{') {
      i = skipTemplateExpr(src, i + 2)
      continue
    }
    i++
  }
  return i
}

/**
 * 逐字符扫描源码，提取所有字符串/模板字面量的静态内容（模板取 ${ 前缀）与起始下标。
 * 不用整源正则：JSX 文本里的撇号（如 don't）会被误当成字符串起点，吞掉后续代码。
 */
function collectLiterals(src) {
  const out = []
  const n = src.length
  let i = 0
  while (i < n) {
    const ch = src[i]
    if (ch !== "'" && ch !== '"' && ch !== '`') {
      i++
      continue
    }
    // JSX 文本里的撇号：单引号且前后都是字母（如 don't）时跳过
    if (ch === "'") {
      let p = i - 1
      while (p >= 0 && /\s/.test(src[p])) p--
      if (p >= 0 && /[A-Za-z]/.test(src[p]) && /[A-Za-z]/.test(src[i + 1] ?? '')) {
        i++
        continue
      }
    }
    const quote = ch
    const start = i
    let text = ''
    i++
    while (i < n) {
      if (src[i] === '\\') {
        text += src[i + 1] ?? ''
        i += 2
        continue
      }
      if (src[i] === quote) {
        i++
        break
      }
      if (quote === '`' && src[i] === '$' && src[i + 1] === '{') {
        i = skipTemplateExpr(src, i + 2)
        continue
      }
      if (quote !== '`' && src[i] === '\n') break
      text += src[i]
      i++
    }
    out.push({ text, index: start })
  }
  return out
}

function isSubpath(spec, base) {
  return spec === base || spec.startsWith(base + '/')
}

// ---------------- 规则 ----------------

// 白名单：域内 @/ import 只准落在系统适配层暴露的稳定面
const ALLOWED_AT_PREFIXES = [
  '@/domains/',
  '@/types/',
  '@/lib/system-adapter',
  '@/lib/workbenchEnvelope',
  '@/images/',
  '@/components/file/FileIcon',
  '@/components/modals/ModalShell',
]

function atImportAllowed(spec) {
  return ALLOWED_AT_PREFIXES.some((prefix) =>
    prefix.endsWith('/') ? spec.startsWith(prefix) : isSubpath(spec, prefix),
  )
}

// 黑名单 b：storage 键命名空间（域只准写 prismclaw.legal.* / prismclaw.medical.* / prismclaw.personal.*）
const ALLOWED_STORAGE_PREFIXES = ['prismclaw.legal.', 'prismclaw.medical.', 'prismclaw.personal.']
const STORAGE_CALL_RE = /\b(?:localStorage|sessionStorage)\s*\.\s*(?:getItem|setItem|removeItem)\s*\(/g

function storageKeyViolations(entry, stripped) {
  const { file, src } = entry
  const usesStorage = /\b(?:localStorage|sessionStorage)\b/.test(stripped)
  const violations = []
  // b-1：存储调用首参是字面量时，必须带域命名空间前缀
  for (const m of stripped.matchAll(STORAGE_CALL_RE)) {
    const openIdx = m.index + m[0].length - 1
    const key = firstArgLiteral(stripped, openIdx)
    if (key !== null && !ALLOWED_STORAGE_PREFIXES.some((p) => key.startsWith(p))) {
      violations.push({
        file,
        line: lineOf(stripped, m.index),
        text: `${m[0].slice(0, m[0].length - 1)}'${key}'…`,
      })
    }
  }
  // b-2：触碰 storage 的文件里，KEY/PREFIX 命名的键常量必须带域命名空间前缀
  //（合法现状：contractReviewText.ts 的 HISTORY_PREFIX = 'prismclaw.legal.contract_review.history'）
  if (usesStorage) {
    const constRe = /\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*(['"`])((?:\\.|(?!\2)[^\\])*)\2/g
    for (const m of stripped.matchAll(constRe)) {
      const [, name, , rawValue] = m
      const value = rawValue.split('${')[0]
      if (!/(KEY|PREFIX)/i.test(name)) continue
      if (!value.includes('.')) continue // 非命名空间形态（如 DOMAIN_KEY = 'legal'）不按 storage 键对待
      if (!ALLOWED_STORAGE_PREFIXES.some((p) => value.startsWith(p))) {
        violations.push({ file, line: lineOf(stripped, m.index), text: `const ${name} = '${value}'` })
      }
    }
  }
  return violations
}

// 黑名单 c 豁免：`subpackages/legal/src/api/client.ts` 是案件看板导入流水线的
// 唯一传输层——`POST /api/files/upload_project` 必须用 multipart（FormData），
// 该接口已在 domain-package-template.md §5.6.1 做 R4 豁免（工作区资料入库）、
// 在 domain-bundle-design.md §8.5 登记接触面。`subpackages/personal/src/api/client.ts`
// 同理（公众号写作的图片上传走同一 multipart 接口）。豁免只给这两个文件，其余域文件
// 仍禁止自建上传通道。
const UPLOAD_EXEMPT_FILES = new Set([
  'subpackages/legal/src/api/client.ts',
  'subpackages/personal/src/api/client.ts',
])

// 黑名单 d 白名单：domain-bundle-design.md §8.5 登记的核心 REST（按域区分）。
// 域自有 /api/<domain>/ 端点另行放行；表外端点一律视为越界。
const CORE_REST_WHITELIST = {
  legal: [
    '/api/workspaces',
    '/api/workspaces/outbox',
    '/api/sessions',
    '/api/files/list',
    '/api/files/search',
    '/api/files/raw',
    '/api/files/download',
    '/api/files/upload_project',
  ],
  medical: [],
  personal: [
    '/api/workspaces',
    '/api/workbench-meta',
    '/api/files/text',
    '/api/files/write_text',
    '/api/files/mkdir',
    '/api/files/delete',
    '/api/files/upload_project',
    '/api/files/raw',
  ],
}

// 把字符串 / 模板字面量内容替换为等长空白（保留引号与换行，索引 / 行号不漂移），
// 避免字符串文本里的 "fetch(" 被当成真实调用。注释已由 stripComments 先行剥离。
function maskStringLiterals(src) {
  let out = ''
  let i = 0
  while (i < src.length) {
    const ch = src[i]
    if (ch !== '"' && ch !== "'" && ch !== '`') {
      out += ch
      i++
      continue
    }
    const quote = ch
    out += ch
    i++
    while (i < src.length) {
      const c = src[i]
      if (c === '\\') {
        out += c
        if (i + 1 < src.length) {
          out += src[i + 1] === '\n' ? '\n' : ' '
          i += 2
        } else {
          i++
        }
        continue
      }
      if (c === quote) {
        out += c
        i++
        break
      }
      out += c === '\n' ? '\n' : ' '
      i++
    }
  }
  return out
}

// 黑名单 h 判定（抽成纯函数便于规则自检）：域内 fetch( 只允许出现在该域
// src/api/client.ts，且首参必须是变量标识符。静态正则的已知边界：无法识别
// window['fetch'](...) 方括号别名与 const f = fetch; f() 数据流别名，需要 AST
// / 类型分析才能彻底覆盖；域内代码评审 + 现行唯一出口约定先兜住现实风险。
function fetchCallViolations(entry, stripped) {
  const code = maskStringLiterals(stripped)
  const isTransportFile = entry.file === `subpackages/${entry.domain}/src/api/client.ts`
  const violations = []
  for (const m of code.matchAll(/\bfetch\s*\(/g)) {
    const afterOpen = code.slice(m.index + m[0].length)
    const firstArgIsVariable = /^\s*[A-Za-z_$][\w$]*\s*[,)]/.test(afterOpen)
    if (isTransportFile && firstArgIsVariable) continue
    violations.push({
      file: entry.file,
      line: lineOf(code, m.index),
      text: isTransportFile
        ? 'fetch(...) 首参必须是变量：先 const url = apiUrl(path)，再 fetch(url, ...)'
        : '域内 fetch( 只允许出现在 src/api/client.ts；请复用 / 扩展该传输层',
    })
  }
  return violations
}

function apiPathAllowed(domain, literal) {
  // 只认真正的接口路径：`../api/client` 这类相对 import 路径不算（前一个字符是 `.` 或 `/`）
  const m = /(?:^|[^./])\/api\//.exec(literal)
  if (!m) return true
  const apiPath = literal.slice(m.index + m[0].length - '/api/'.length)
  if (apiPath.startsWith(`/api/${domain}/`)) return true
  const allowed = CORE_REST_WHITELIST[domain] ?? []
  return allowed.some((prefix) => {
    if (!apiPath.startsWith(prefix)) return false
    const next = apiPath[prefix.length]
    return next === undefined || next === '/' || next === '?' || next === '#'
  })
}

// 黑名单 f：域目录互引（legal 引 ../../medical 或反之）
function posixDirname(p) {
  const i = p.lastIndexOf('/')
  return i < 0 ? '' : p.slice(0, i)
}

function resolveRelative(fromFile, spec) {
  const parts = `${posixDirname(fromFile) ? posixDirname(fromFile) + '/' : ''}${spec}`.split('/')
  const stack = []
  for (const seg of parts) {
    if (seg === '' || seg === '.') continue
    if (seg === '..') stack.pop()
    else stack.push(seg)
  }
  return stack.join('/')
}

function crossDomainViolations(entry, imports) {
  const { file, domain } = entry
  const violations = []
  for (const imp of imports) {
    if (!imp.specifier.startsWith('./') && !imp.specifier.startsWith('../')) continue
    const resolved = resolveRelative(file, imp.specifier)
    const m = /(?:^|\/)subpackages\/(legal|medical|personal)(?:\/|$)/.exec(resolved)
    if (m && m[1] !== domain) {
      violations.push({ file, line: imp.line, text: `import '${imp.specifier}' → subpackages/${m[1]}` })
    }
  }
  return violations
}

// ---------------- 分析汇总 ----------------

function analyze() {
  const findings = {
    whitelist: [],
    storesContext: [],
    storageKeys: [],
    forbiddenIdents: [],
    fetchCoreApi: [],
    fetchLocations: [],
    themeWrites: [],
    crossDomain: [],
    chatInputBox: [],
  }
  for (const entry of collectSources()) {
    const stripped = stripComments(entry.src)
    const isScript = /\.tsx?$/.test(entry.file)
    const imports = isScript ? findImports(stripped) : []

    for (const imp of imports) {
      // 白名单前缀
      if (imp.specifier.startsWith('@/') && !atImportAllowed(imp.specifier)) {
        findings.whitelist.push({
          file: entry.file,
          line: imp.line,
          text: `import '${imp.specifier}'`,
        })
      }
      // 黑名单 a：@/stores、@/context（含无子路径形态）
      if (isSubpath(imp.specifier, '@/stores') || isSubpath(imp.specifier, '@/context')) {
        findings.storesContext.push({
          file: entry.file,
          line: imp.line,
          text: `import '${imp.specifier}'`,
        })
      }
      // 黑名单 g：ChatInputBox import
      if (/\bChatInputBox\b/.test(imp.span)) {
        findings.chatInputBox.push({
          file: entry.file,
          line: imp.line,
          text: `import '${imp.specifier}'`,
        })
      }
    }

    if (isScript) {
      // 黑名单 b：storage 键命名空间
      findings.storageKeys.push(...storageKeyViolations(entry, stripped))
      // 黑名单 c：FormData / XMLHttpRequest / FileBlock 标识符
      if (!UPLOAD_EXEMPT_FILES.has(entry.file)) {
        for (const m of stripped.matchAll(/\b(?:FormData|XMLHttpRequest|FileBlock)\b/g)) {
          findings.forbiddenIdents.push({
            file: entry.file,
            line: lineOf(stripped, m.index),
            text: m[0],
          })
        }
      }
      // 黑名单 d：含 /api/ 的字面量必须是域自有端点或 §8.5 登记的核心 REST。
      // 扫整份源码而非只看 fetch( 实参：域内传输层普遍是 request<T>('/api/...')、
      // authedUrl('/api/...')，只看 fetch 字面量会漏检。
      for (const literal of collectLiterals(stripped)) {
        if (!/(?:^|[^./])\/api\//.test(literal.text)) continue
        if (apiPathAllowed(entry.domain, literal.text)) continue
        findings.fetchCoreApi.push({
          file: entry.file,
          line: lineOf(stripped, literal.index),
          text: JSON.stringify(literal.text),
        })
      }
      // 黑名单 h：域内 fetch( 只允许出现在该域 src/api/client.ts 且首参为变量
      // （字符串字面量内的 "fetch(" 已屏蔽，不算调用）。
      findings.fetchLocations.push(...fetchCallViolations(entry, stripped))
    }

    // 黑名单 e：域 src 写主题（扫 css / ts / tsx 源）
    for (const m of stripped.matchAll(/:root\s*\{/g)) {
      findings.themeWrites.push({ file: entry.file, line: lineOf(stripped, m.index), text: ':root {' })
    }
    for (const m of stripped.matchAll(/setProperty\s*\(\s*['"`]--/g)) {
      findings.themeWrites.push({
        file: entry.file,
        line: lineOf(stripped, m.index),
        text: "setProperty('--…",
      })
    }

    // 黑名单 f：域目录互引
    findings.crossDomain.push(...crossDomainViolations(entry, imports))
  }
  return findings
}

function assertClean(rule, hint, violations) {
  if (violations.length === 0) return
  const detail = violations.map((v) => `  ${v.file}:${v.line}  ${v.text}`).join('\n')
  assert.fail(`域边界违规（${rule}）：\n${detail}\n修复指引：${hint}`)
}

const findings = analyze()

// ---------------- 用例：白名单 + 黑名单 a–h 各一条 ----------------

test('白名单前缀：域内 @/ import 只准落在系统适配层暴露的稳定面', () => {
  assertClean(
    '白名单前缀',
    '域内 @/ import 只允许 @/domains/、@/types/、@/lib/system-adapter、' +
      '@/lib/workbenchEnvelope、@/images/、@/components/file/FileIcon、' +
      '@/components/modals/ModalShell；需要新能力时先扩展 @/lib/system-adapter 门面，不要直接引核心内部模块。',
    findings.whitelist,
  )
})

test('黑名单 a：域内不得 import @/stores 与 @/context', () => {
  assertClean(
    '黑名单 a',
    '域不得依赖核心全局 store / context；状态经 @/domains/handoff 交接通道与 ' +
      '@/lib/system-adapter 门面获取。',
    findings.storesContext,
  )
})

test('黑名单 b：域内 storage 键必须带 prismclaw.legal. / prismclaw.medical. / prismclaw.personal. 命名空间', () => {
  assertClean(
    '黑名单 b',
    'localStorage/sessionStorage 的键常量与字面量首参必须以 prismclaw.legal.、' +
      'prismclaw.medical. 或 prismclaw.personal. 开头（可再拼账号后缀），避免跨域/跨账号串数据。',
    findings.storageKeys,
  )
})

test('黑名单 c：域内不得出现 FormData / XMLHttpRequest / FileBlock 标识符', () => {
  assertClean(
    '黑名单 c',
    '文件上传与文件块渲染走 @/domains/handoff 交接通道与 FileIcon/ModalShell 白名单组件，' +
      '域内不得自建 FormData/XHR 通道或引 FileBlock。',
    findings.forbiddenIdents,
  )
})

test('黑名单 d：域内 /api/ 字面量只准打域自有端点或 §8.5 登记的核心 REST', () => {
  assertClean(
    '黑名单 d',
    '域内所有含 /api/ 的字符串/模板字面量（含 request/authedUrl/fetch 实参）必须是 ' +
      '/api/<域>/ 自有端点，或 domain-bundle-design.md §8.5 登记的核心 REST 白名单；' +
      '新增核心接口先改 §8.5 边界表与 CORE_REST_WHITELIST，再改码。',
    findings.fetchCoreApi,
  )
})

test('黑名单 e：域 src 不得写主题（:root { / setProperty(--…）', () => {
  assertClean(
    '黑名单 e',
    '主题变量由核心统一定义与下发；域样式只消费变量，不得写 :root 或 setProperty 主题。',
    findings.themeWrites,
  )
})

test('黑名单 f：legal、medical、personal 不得相对路径互引', () => {
  assertClean(
    '黑名单 f',
    '域之间互相独立（对应后端 c4-domain-independence），共享能力一律经 ' +
      '@/domains/ 与 @/lib/system-adapter 提供。',
    findings.crossDomain,
  )
})

test('黑名单 g：域内不得 import ChatInputBox', () => {
  assertClean(
    '黑名单 g',
    '会话输入框属核心组件；域通过 submitHandoff 交接文本，不直连 ChatInputBox。',
    findings.chatInputBox,
  )
})

test('黑名单 h：域内 fetch( 只允许出现在 src/api/client.ts 且首参为变量', () => {
  // 规则自检（不依赖真实域源码）：字符串 / 注释文本里的 fetch( 不算真实调用。
  const domain = 'personal'
  const transport = `subpackages/${domain}/src/api/client.ts`
  const component = `subpackages/${domain}/src/pages/x.tsx`
  assert.deepEqual(
    fetchCallViolations(
      { file: component, domain },
      "const note = 'never call fetch( here)'\nconst t = `fetch(/x)`\nconst x = 1",
    ),
    [],
  )
  // 传输层：变量首参放行；嵌套 apiUrl(...) 首参拦截。
  assert.deepEqual(
    fetchCallViolations({ file: transport, domain }, 'const url = apiUrl("/x")\nawait fetch(url, init)'),
    [],
  )
  assert.equal(
    fetchCallViolations({ file: transport, domain }, 'await fetch(apiUrl("/x"), {})').length,
    1,
  )
  // 非传输层：即使首参是变量也拦截。
  assert.equal(fetchCallViolations({ file: component, domain }, 'fetch(url)').length, 1)
  // 屏蔽字符串后行号不漂移（违规在第 3 行）。
  const lined = fetchCallViolations(
    { file: component, domain },
    "const a = 'fetch(1)'\nconst b = 2\nfetch(url)",
  )
  assert.equal(lined[0]?.line, 3)

  assertClean(
    '黑名单 h',
    'HTTP 出口收敛到各域 src/api/client.ts：先 const url = apiUrl(path)，再 fetch(url, init)；' +
      '其它模块需要接口时复用 / 扩展 client.ts 导出的 request，不得散落 fetch 或嵌套 apiUrl(...) 实参。' +
      '已知静态边界：window["fetch"] 方括号别名与 fetch 函数别名无法用正则识别，需 AST/评审兜底。',
    findings.fetchLocations,
  )
})
