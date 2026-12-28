/**
 * 文章元数据辅助 —— 信封名校验、工作区名净化、字数 / 阅读时长 / 摘要 / 时间排序与格式化。
 *
 * 两层名字口径（与设计稿 §4.1 / §4.8 一致）：信封 `name` 是业务权威标题（核心只要求 strip 非空、
 * ≤200、不含 Cc 控制字符，允许任意可打印字符，由 `normalizeEnvelopeName` 收口）；核心工作区名
 * 受白名单 + ≤64 收窄，由 `sanitizeWorkspaceName` 净化，仅用于工作区目录 / 核心侧展示。
 *
 * 标题净化与核心 `workspace.py` `_WORKSPACE_NAME_ALLOWED_RE`
 * （`^[\u4e00-\u9fa5a-zA-Z0-9 \u3000_-]+$`，≤64）保持同源。
 */

import { ENVELOPE_NAME_MAX } from '@/lib/workbenchEnvelope'

/** 与后端 `workspace.py::_WORKSPACE_NAME_ALLOWED_RE` 逐字符一致（含全角空格 `\u3000`）。 */
const ALLOWED_NAME_RE = /^[\u4e00-\u9fa5a-zA-Z0-9 \u3000_-]+$/
const MAX_WORKSPACE_NAME_LENGTH = 64
export const FALLBACK_TITLE = '未命名文章'

/**
 * 把完整文章标题净化为核心工作区名：
 * 逐字符过滤白名单之外的字符 → 截断 64 → trim 后为空回落「未命名文章」。
 *
 * 不能简单整串测试正则后丢弃：标题常含标点，整串丢弃会把「把一件事讲清楚，比讲得漂亮更重要」
 * 变成空串，导致所有文章工作区名都叫「未命名文章」。
 */
export function sanitizeWorkspaceName(title: string): string {
  let kept = ''
  for (const ch of title) {
    if (ALLOWED_NAME_RE.test(ch)) kept += ch
  }
  const trimmed = kept.trim().slice(0, MAX_WORKSPACE_NAME_LENGTH).trim()
  return trimmed || FALLBACK_TITLE
}

/** 标题是否含至少一个非空白白名单字符（重命名时据此决定是否同步工作区名，避免无意义改名）。 */
export function hasAllowedNameChars(title: string): boolean {
  for (const ch of title) {
    if (ch !== ' ' && ch !== '\u3000' && ALLOWED_NAME_RE.test(ch)) return true
  }
  return false
}

/** 去围栏代码、去 Markdown 标记符、合并空白。 */
function plainText(md: string): string {
  return md
    .replace(/```[\s\S]*?```/g, ' ')
    .replace(/[#>*`\-|!\[\]()]/g, ' ')
    .replace(/\s+/g, ' ')
    .trim()
}

/** 字数：`plainText` 后计非空白字符数。 */
export function wordCount(md: string): number {
  return plainText(md).replace(/\s/g, '').length
}

/** 预计阅读时长（分钟）：`max(1, round(字数 / 400))`。 */
export function readingMinutes(md: string): number {
  return Math.max(1, Math.round(wordCount(md) / 400))
}

/** 摘要：前两行非空且非标题 / 代码围栏 / 表格 / 分隔线的行，`plainText` 后截 72 字。 */
export function excerptOf(md: string): string {
  const lines = md
    .split('\n')
    .map((line) => line.trim())
    .filter(
      (line) =>
        line &&
        !line.startsWith('#') &&
        !line.startsWith('```') &&
        !line.startsWith('|') &&
        !line.startsWith('---'),
    )
  return plainText(lines.slice(0, 2).join(' ')).slice(0, 72)
}

function pad2(value: number): string {
  return String(value).padStart(2, '0')
}

/**
 * ISO 8601 → `YYYY-MM-DD HH:mm` 后取 `slice(5)` → `MM-DD HH:mm`（展示口径）。
 *
 * 不能直接 `iso.slice(5)`：信封存的是 ISO 8601，
 * 截取会得到 `"12-22T10:42"`。统一按本地时间格式化；非法输入回落空串由调用方兜底。
 */
export function formatUpdatedAt(iso: string): string {
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  const formatted =
    `${date.getFullYear()}-${pad2(date.getMonth() + 1)}-${pad2(date.getDate())} ` +
    `${pad2(date.getHours())}:${pad2(date.getMinutes())}`
  return formatted.slice(5)
}

/**
 * 信封 `name` 域内统一收口（创建 / 重命名 / 存量迁移 / 导入都必须经过这里）：
 * 剔除 Cc 控制字符（核心校验直接拒绝，域内选择净化而非让 PUT 失败）→ trim →
 * 按码点截断到 `ENVELOPE_NAME_MAX`（emoji 等代理对按一个字符计，与后端 `len()` 对齐）→
 * 再次 trim；为空回落 `FALLBACK_TITLE`。
 */
export function normalizeEnvelopeName(title: string): string {
  const cleaned = title.replace(/\p{Cc}/gu, '')
  const trimmed = cleaned.trim()
  const chars = Array.from(trimmed)
  const bounded =
    chars.length > ENVELOPE_NAME_MAX ? chars.slice(0, ENVELOPE_NAME_MAX).join('') : trimmed
  return bounded.trim() || FALLBACK_TITLE
}

/** ISO 8601 → 时间戳；缺失 / 非法返回 `-Infinity`（排序排最后，与后端 `_updated_sort_key` 同口径）。 */
function updatedAtTime(value: string | null | undefined): number {
  if (!value) return Number.NEGATIVE_INFINITY
  const time = Date.parse(value)
  return Number.isNaN(time) ? Number.NEGATIVE_INFINITY : time
}

/**
 * 看板排序比较器：`updatedAt` 降序，缺失 / 非法时间排后；时间并列按 `id` 升序兜底，
 * 保证顺序确定（与后端 `GET /api/workbench-meta` 的二级排序键一致）。
 */
export function compareUpdatedAtDesc(
  a: { updatedAt: string; id: string },
  b: { updatedAt: string; id: string },
): number {
  const ta = updatedAtTime(a.updatedAt)
  const tb = updatedAtTime(b.updatedAt)
  if (ta !== tb) {
    if (!Number.isFinite(ta)) return 1
    if (!Number.isFinite(tb)) return -1
    return tb - ta
  }
  return a.id < b.id ? -1 : a.id > b.id ? 1 : 0
}
