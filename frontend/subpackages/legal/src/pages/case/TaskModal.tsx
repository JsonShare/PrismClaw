import { useState } from 'react'
import { ChevronDown, Send } from 'lucide-react'
import { bindForCaseTask } from '../../data/expert'
import { useCaseUi } from './caseContext'
import { runCaseHandoff } from './handoff'
import { CASE_TASKS, TASK_ORDER } from './tasks'
import { btnPrimary, CaseModal } from './ui'

/**
 * 案件 AI 助手弹层（v3.10）：快捷任务 chips（点选填入可编辑草稿）+ 自定义输入 + 发送。
 *
 * 未选快捷任务时按「案件咨询」（ask）提交；提交走 `runCaseHandoff`（D1 时序），
 * committed 后核心照常跳会话执行。本弹层只负责提交，不渲染假消息流/假回执。
 */
export function TaskModal({ onClose }: { onClose: () => void }) {
  const { caseId, detail, applyDetail, toast, archived } = useCaseUi()

  const [selected, setSelected] = useState<string | null>(null)
  const [draft, setDraft] = useState('')
  const [chipsOpen, setChipsOpen] = useState(true)
  const [sending, setSending] = useState(false)

  const taskKey = selected ?? 'ask'
  const task = CASE_TASKS[taskKey]
  /** §5.6 绑定：案件类别 → 专家；技能按持有降级（无持有=只绑 persona）。 */
  const binding = bindForCaseTask(taskKey, detail.data.caseType)

  const pick = (key: string) => {
    setSelected(key)
    setDraft(CASE_TASKS[key].prompt)
  }

  const send = async () => {
    const text = draft.trim()
    if (!text) {
      toast('请输入任务内容', 'err')
      return
    }
    setSending(true)
    try {
      const accepted = await runCaseHandoff({
        caseId,
        detail,
        task: task.task,
        title: task.label,
        userText: text,
        toast,
        applyDetail,
        expertId: binding.expertId,
        skillIds: binding.skillIds,
      })
      if (accepted) onClose()
    } finally {
      setSending(false)
    }
  }

  return (
    <CaseModal title="案件 AI 助手" onClose={onClose} maxWidth={640}>
      <div className="flex flex-col gap-3">
        {/* 快捷任务：点选填入草稿（可继续编辑） */}
        <div>
          <button
            type="button"
            className="flex w-full items-center justify-between text-[length:var(--fs-sm)] font-medium text-[var(--legal-text-2)]"
            aria-expanded={chipsOpen}
            onClick={() => setChipsOpen((prev) => !prev)}
          >
            快捷任务
            <ChevronDown
              size={16}
              aria-hidden="true"
              className={chipsOpen ? 'transition-transform' : 'rotate-180 transition-transform'}
            />
          </button>
          {chipsOpen && (
            <div className="mt-2.5 grid grid-cols-2 gap-2 sm:grid-cols-3">
              {TASK_ORDER.map((key) => {
                const item = CASE_TASKS[key]
                const Icon = item.icon
                const active = selected === key
                return (
                  <button
                    key={key}
                    type="button"
                    aria-pressed={active}
                    className={`flex min-h-[36px] items-center gap-1.5 rounded-[var(--radius-control)] px-2.5 py-1.5 text-left text-[length:var(--fs-sm)] transition-colors ${
                      active
                        ? 'bg-[var(--legal-accent)] text-white'
                        : 'bg-[var(--legal-accent-soft)] text-[var(--legal-accent)] hover:bg-[var(--legal-accent-halo)]'
                    }`}
                    onClick={() => pick(key)}
                  >
                    <Icon size={15} aria-hidden="true" className="shrink-0" />
                    <span className="truncate">{item.label}</span>
                  </button>
                )
              })}
            </div>
          )}
        </div>

        {/* 输入区：选中快捷任务后带入草稿，可直接改或自定义 */}
        <div className="rounded-[var(--radius-card)] bg-[var(--legal-surface-2)] p-3">
          <textarea
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            placeholder="告诉 AI 要写什么、怎么修改……"
            aria-label="任务内容"
            rows={5}
            className="w-full resize-y bg-transparent text-[length:var(--fs-sm)] text-[var(--legal-text)] outline-none placeholder:text-[var(--legal-text-3)]"
          />
          <div className="mt-2 flex justify-end">
            <button
              type="button"
              className={btnPrimary}
              disabled={archived || sending}
              onClick={() => void send()}
            >
              <span className="flex items-center gap-1.5">
                <Send size={14} aria-hidden="true" /> {sending ? '提交中…' : '发送'}
              </span>
            </button>
          </div>
        </div>
      </div>
    </CaseModal>
  )
}
