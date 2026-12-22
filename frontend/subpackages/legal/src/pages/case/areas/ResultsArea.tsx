import { useEffect, useState } from 'react'
import { ChevronDown, Download, Eye, FileText } from 'lucide-react'
import * as api from '../../../api/client'
import type { OutboxFileItem, RunRecord } from '../../../types/case'
import { useCaseUi } from '../caseContext'
import { btnGhost, chip, chipBase, formatDateDisplay, formatMtime, formatSize, muted, panel, panelTitle, rowShell } from '../ui'

const RAW_LIMIT = 25 * 1024 * 1024

const KIND_LABELS: Record<string, string> = {
  import: '导入',
  ai_organize: 'AI 整理',
  handoff: '任务交接',
  confirm: '确认',
  search: '检索',
  archive: '归档',
}

const STATUS_TONES: Record<string, string> = {
  pending: 'bg-[var(--legal-violet-soft)] text-[var(--legal-violet)]',
  committed: 'bg-[var(--legal-success-soft)] text-[var(--legal-success)]',
  failed: 'bg-[var(--legal-danger-bg)] text-[var(--legal-danger)]',
  cancelled: 'bg-[var(--legal-danger-bg)] text-[var(--legal-danger)]',
}

const STATUS_LABELS: Record<string, string> = {
  pending: '执行中',
  committed: '已回流',
  failed: '失败',
  cancelled: '已取消',
}

function recordSummary(record: RunRecord): string {
  const payload = record.payload
  const pick = (...keys: string[]) => {
    for (const key of keys) {
      const value = payload[key]
      if (typeof value === 'string' && value) return value
    }
    return ''
  }
  if (record.kind === 'import') return `登记 ${String(payload.registered ?? 0)} 份`
  return pick('title', 'query', 'targetId', 'action', 'outFile')
}

/**
 * 成果区（v9.3）：AI 生成文书聚合（会话 outbox）+ 运行记录 `<details>` 折叠在下方
 * （原 records 区并入；类案检索按设计移除不渲染，searches 契约保留）。
 * v3.9：生成入口收敛到案件头「AI 任务」菜单，本区不再有模板弹层。
 */
export function ResultsArea() {
  const { caseId, detail, toast } = useCaseUi()
  const data = detail.data

  const [items, setItems] = useState<OutboxFileItem[]>([])
  const [truncated, setTruncated] = useState(false)
  const [loaded, setLoaded] = useState(false)

  useEffect(() => {
    let alive = true
    api
      .fetchOutbox(caseId)
      .then((res) => {
        if (!alive) return
        setItems(res.items)
        setTruncated(res.truncated)
        setLoaded(true)
      })
      .catch(() => {
        if (alive) setLoaded(true)
      })
    return () => {
      alive = false
    }
  }, [caseId])

  const preview = (item: OutboxFileItem) => {
    if (item.size_bytes > RAW_LIMIT) {
      toast('文件超过 25MB，无法在线预览，请下载查看', 'err')
      return
    }
    window.open(api.fileRawUrl(caseId, item.rel_path), '_blank', 'noopener,noreferrer')
  }

  const runRecords = [...data.runRecords].reverse()
  return (
    <div className="flex flex-col gap-7">
      <section className={panel}>
        <div className={panelTitle}>
          <span>
            成果文件{' '}
            <span className="ml-1.5 rounded-[var(--radius-control)] bg-[var(--legal-surface-2)] px-2 py-0.5 text-[length:var(--fs-xs)] font-normal text-[var(--legal-text-2)]">
              {items.length}
            </span>
          </span>
        </div>
        {!loaded ? (
          <p className={muted}>加载中…</p>
        ) : items.length === 0 ? (
          <p className={muted}>暂无成果文件，从案件头「案件 AI 助手」生成文书。</p>
        ) : (
          <ul className="flex flex-col gap-0.5">{/* 行内按钮自身 min-h 36px，纵向再给大 padding 条目会显得松散：py-1 + gap-0.5 收紧行距 */}
            {items.map((item) => (
              <li
                key={item.rel_path}
                className={`${rowShell} flex flex-wrap items-center gap-x-3 gap-y-1 py-1 text-[length:var(--fs-sm)]`}
              >
                <FileText size={18} className="shrink-0 text-[var(--legal-text-2)]" aria-hidden="true" />
                <span className="min-w-0 grow truncate font-medium text-[var(--legal-text)]">{item.name}</span>
                <span className={`${muted} shrink-0`}>
                  {formatSize(item.size_bytes)} · {formatMtime(item.mtime_ms)}
                </span>
                <span className="flex shrink-0 items-center gap-1">
                  <button type="button" className={btnGhost} onClick={() => preview(item)}>
                    <span className="flex items-center gap-1.5">
                      <Eye size={14} aria-hidden="true" /> 预览
                    </span>
                  </button>
                  <a className={btnGhost} href={api.fileDownloadUrl(caseId, item.rel_path)} download={item.name}>
                    <span className="flex items-center gap-1.5">
                      <Download size={14} aria-hidden="true" /> 下载
                    </span>
                  </a>
                </span>
              </li>
            ))}
          </ul>
        )}
        {truncated && (
          <p className="-mx-2 mt-3 rounded-[var(--radius-control)] bg-[var(--legal-warn-bg)] px-2 py-2 text-[length:var(--fs-xs)] text-[var(--legal-warn-text)]">
            成果列表已截断（聚合上限 2000 条），仅显示最近部分。
          </p>
        )}
      </section>

      {/* 运行记录（原 records 区并入，折叠在下方）；折叠箭头沿用系统组件标准：
          ChevronDown + 收起 -rotate-90 / 展开 rotate-0（命名 group 防嵌套 details 互相命中） */}
      <details className="group/rec">
        <summary className="mb-3.5 flex cursor-pointer list-none items-center gap-1.5 text-[length:var(--fs-lg)] font-semibold leading-[1.35] text-[var(--legal-text)] [&::-webkit-details-marker]:hidden">
          {/* 箭头放行尾（与内层记录行一致）：标题文字左沿才能与上方「成果文件」标题对齐 */}
          运行记录（{runRecords.length}）
          <ChevronDown
            size={16}
            strokeWidth={2}
            aria-hidden="true"
            className="shrink-0 text-[var(--legal-text-3)] transition-transform duration-200 -rotate-90 group-open/rec:rotate-0"
          />
        </summary>
        <div>
          {runRecords.length === 0 ? (
            <p className={muted}>暂无运行记录</p>
          ) : (
            <ul className="flex flex-col gap-1.5">
              {runRecords.map((record) => {
                const status = typeof record.payload.status === 'string' ? record.payload.status : null
                const statusText = status ? (STATUS_LABELS[status] ?? status) : null
                return (
                  <li key={record.id}>
                    <details className={`${rowShell} group/recrow py-1.5`}>
                      <summary className="flex cursor-pointer list-none items-center gap-2 text-[length:var(--fs-sm)] [&::-webkit-details-marker]:hidden">
                        {/* label 按内容自适应宽度（允许长短不一），不留固定宽度的空白 */}
                        <span className={`${chip} shrink-0`}>
                          {KIND_LABELS[record.kind] ?? record.kind}
                        </span>
                        <span className="mono shrink-0 text-left text-[length:var(--fs-xs)] text-[var(--legal-text-2)]">
                          {record.id}
                        </span>
                        <span className="min-w-0 grow truncate text-left text-[var(--legal-text)]">
                          {recordSummary(record)}
                        </span>
                        {statusText && (
                          <span
                            className={`${chipBase} ${
                              status && STATUS_TONES[status]
                                ? STATUS_TONES[status]
                                : 'bg-[var(--legal-surface-2)] text-[var(--legal-text-2)]'
                            }`}
                          >
                            {statusText}
                          </span>
                        )}
                        <time className={`${muted} mono shrink-0`}>{formatDateDisplay(record.createdAt)}</time>
                        <ChevronDown
                          size={14}
                          strokeWidth={2}
                          aria-hidden="true"
                          className="shrink-0 text-[var(--legal-text-3)] transition-transform duration-200 -rotate-90 group-open/recrow:rotate-0"
                        />
                      </summary>
                      <pre className="-mx-2 mt-2 overflow-x-auto whitespace-pre-wrap break-all rounded bg-[var(--legal-surface-2)] px-2 py-2 text-[length:var(--fs-xs)] text-[var(--legal-text-2)]">
                        {JSON.stringify(record.payload, null, 2)}
                      </pre>
                    </details>
                  </li>
                )
              })}
            </ul>
          )}
        </div>
      </details>
    </div>
  )
}
