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

/** 从 openIdx（'(' 下标）起截取平衡括号内的实参文本，跳过字符串内容。 */
function sliceBalanced(src, openIdx) {
  let depth = 0
  let i = openIdx
  while (i < src.length) {
    const ch = src[i]
    if (ch === "'" || ch === '"' || ch === '`') {
      const quote = ch
      i++
      while (i < src.length && src[i] !== quote) {
        if (src[i] === '\\') i++
        i++
      }
    } else if (ch === '(') {
      depth++
    } else if (ch === ')') {
      depth--
      if (depth === 0) return src.slice(openIdx + 1, i)
    }
    i++
  }
  return src.slice(openIdx + 1)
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

/** 提取字符串/模板字面量的静态内容（模板取 ${ 前缀）。 */
function literalsIn(text) {
  const out = []
  for (const m of text.matchAll(/(['"`])((?:\\.|(?!\1)[^\\])*)\1/g)) {
    out.push(m[2].split('${')[0])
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
  '@/images/',
  '@/components/file/FileIcon',
  '@/components/modals/ModalShell',
]

function atImportAllowed(spec) {
  return ALLOWED_AT_PREFIXES.some((prefix) =>
    prefix.endsWith('/') ? spec.startsWith(prefix) : isSubpath(spec, prefix),
  )
}

// 黑名单 b：storage 键命名空间（域只准写 prismclaw.legal.* / prismclaw.medical.*）
const ALLOWED_STORAGE_PREFIXES = ['prismclaw.legal.', 'prismclaw.medical.']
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
// 在 domain-bundle-design.md §8.5 登记接触面。豁免只给这一个文件，其余域文件
// 仍禁止自建上传通道。
const UPLOAD_EXEMPT_FILES = new Set(['subpackages/legal/src/api/client.ts'])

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
    const m = /(?:^|\/)subpackages\/(legal|medical)(?:\/|$)/.exec(resolved)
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
      // 黑名单 d：fetch( 的 URL 字面量含 /api/ 就必须是域自有端点
      for (const m of stripped.matchAll(/\bfetch\s*\(/g)) {
        const openIdx = m.index + m[0].length - 1
        const args = sliceBalanced(stripped, openIdx)
        for (const literal of literalsIn(args)) {
          if (!literal.includes('/api/')) continue
          if (literal.includes('/api/legal/') || literal.includes('/api/medical/')) continue
          findings.fetchCoreApi.push({
            file: entry.file,
            line: lineOf(stripped, m.index),
            text: `fetch(${JSON.stringify(literal)}…)`,
          })
        }
      }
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

// ---------------- 用例：白名单 + 黑名单 a–g 各一条 ----------------

test('白名单前缀：域内 @/ import 只准落在系统适配层暴露的稳定面', () => {
  assertClean(
    '白名单前缀',
    '域内 @/ import 只允许 @/domains/、@/types/、@/lib/system-adapter、@/images/、' +
      '@/components/file/FileIcon、@/components/modals/ModalShell；' +
      '需要新能力时先扩展 @/lib/system-adapter 门面，不要直接引核心内部模块。',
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

test('黑名单 b：域内 storage 键必须带 prismclaw.legal. / prismclaw.medical. 命名空间', () => {
  assertClean(
    '黑名单 b',
    'localStorage/sessionStorage 的键常量与字面量首参必须以 prismclaw.legal. 或 ' +
      'prismclaw.medical. 开头（可再拼账号后缀），避免跨域/跨账号串数据。',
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

test('黑名单 d：域内 fetch 只准打域自有 /api/legal/、/api/medical/ 端点', () => {
  assertClean(
    '黑名单 d',
    'fetch 的 URL 含 /api/ 时必须是 /api/legal/ 或 /api/medical/ 域自有端点；' +
      '核心私有端点（如 /api/sessions）不得被域直连。',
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

test('黑名单 f：legal 与 medical 不得相对路径互引', () => {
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
