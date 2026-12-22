import { useRef, useState } from 'react'
import { Check, FolderUp, FileUp } from 'lucide-react'
import * as api from '../../api/client'
import { ApiError } from '../../api/client'
import type { SkippedFile, UploadedFile } from '../../types/case'
import { CASE_CATEGORIES } from '../../data/expert'
import { withWriteLock } from './caseContext'
import { btn, btnPrimary, CaseModal, input, inputDanger, muted, validateCaseName } from './ui'

/**
 * 导入弹层（设计 §5.1：三步可续传流水线，第③步写元数据 = 提交标记）。
 *
 *   ① POST /api/workspaces（409 = 已存在 → 转续传）
 *   ② POST /api/files/upload_project?path=materials（保留层级）
 *   ③ POST /api/legal/case（409 → reconcile 对账补登记）
 *
 * 任一步失败 → 中断态：放弃（DELETE 工作区，走 G3 四分支）/ 续传（从失败步重试）。
 * 「新建空案件」跳过 ②（mode='empty'）。
 */

type Phase = 'form' | 'running' | 'interrupted' | 'done'
type Step = 1 | 2 | 3

interface PickedFile {
  file: File
  /** 保留层级的相对路径（目录选择时为 webkitRelativePath）。 */
  relativeName: string
}

function newCaseId(): string {
  const bytes = new Uint8Array(4)
  crypto.getRandomValues(bytes)
  return `case-${Array.from(bytes, (byte) => byte.toString(16).padStart(2, '0')).join('')}`
}

const STEP_LABELS: Record<Step, string> = {
  1: '① 创建工作区',
  2: '② 上传到 materials/',
  3: '③ 完成登记',
}

export function ImportModal({
  mode,
  onClose,
  onOpenCase,
  toast,
}: {
  mode: 'import' | 'empty'
  onClose: () => void
  onOpenCase: (caseId: string) => void
  toast: (message: string, kind?: 'ok' | 'err') => void
}) {
  const empty = mode === 'empty'
  const caseIdRef = useRef(newCaseId())
  const uploadedRef = useRef<UploadedFile[]>([])

  const [phase, setPhase] = useState<Phase>('form')
  const [step, setStep] = useState<Step>(1)
  const [failedStep, setFailedStep] = useState<Step | null>(null)
  const [name, setName] = useState('')
  const [cause, setCause] = useState('')
  /** §5.6 案件类别（新建时选择；类别→专家动态绑定依据），缺省「通用」。 */
  const [caseType, setCaseType] = useState('通用')
  const [files, setFiles] = useState<PickedFile[]>([])
  const [formError, setFormError] = useState<string | null>(null)
  const [runError, setRunError] = useState('')
  const [skipped, setSkipped] = useState<Array<{ name: string; code: string }>>([])
  const [registered, setRegistered] = useState(0)
  const [busy, setBusy] = useState(false)
  const [submitted, setSubmitted] = useState(false)

  const nameError = validateCaseName(name)
  const showNameError = submitted || name.length > 0 ? nameError : null

  const pickFiles = (picked: FileList | null) => {
    if (!picked || picked.length === 0) return
    // 先物化成数组：调用方随后会 `value = ''` 清空输入框，FileList 是活的，
    // 把 Array.from 放进 setState 更新器里会读到已被清空的列表
    const next = Array.from(picked).map((file) => ({
      file,
      relativeName: file.webkitRelativePath || file.name,
    }))
    setFiles((prev) => [...prev, ...next])
  }

  /* ── 三步执行 ─────────────────────────────────────────── */

  const run = async (from: Step) => {
    setBusy(true)
    setPhase('running')
    setFailedStep(null)
    setRunError('')
    const caseId = caseIdRef.current
    let at: Step = from
    let skippedList: SkippedFile[] = []
    try {
      if (at === 1) {
        setStep(1)
        try {
          await api.createWorkspace({ id: caseId, name: name.trim() })
        } catch (error) {
          // 409 = 工作区已存在 → 续传模式，不是失败
          if (!(error instanceof ApiError && error.status === 409)) throw error
        }
        at = empty ? 3 : 2
      }
      if (at === 2) {
        setStep(2)
        const res = await api.uploadProject(
          caseId,
          'materials',
          files.map((item) => ({ file: item.file, relativeName: item.relativeName })),
        )
        uploadedRef.current = res.files.map((item) => ({
          path: item.path,
          originalName: item.original_name,
        }))
        skippedList = res.skipped
        setSkipped(skippedList)
        at = 3
      }
      if (at === 3) {
        setStep(3)
        // 提交标记 / 对账 / 补改名三连写整体占一个写槽（与工作区写串行）
        await withWriteLock(async () => {
          try {
            await api.createCase({
              id: caseId,
              name: name.trim(),
              cause: cause.trim(),
              caseType,
              materials: uploadedRef.current.map((item) => ({ path: item.path })),
            })
          } catch (error) {
            // 409 = 信封已存在（上次中断在写入之后）→ 转对账续传
            if (!(error instanceof ApiError && error.status === 409)) throw error
          }
          const res = await api.reconcileCase(caseId, {
            uploaded: uploadedRef.current,
            skipped: skippedList,
          })
          setRegistered(res.materials.length)
          // reconcile 新建的信封 name 暂用 caseId：续传完成后补一次改名
          const detail = await api.fetchCase(caseId)
          if (detail.name === caseId) await api.patchCase(caseId, { name: name.trim() })
        })
      }
      setPhase('done')
    } catch (error) {
      setFailedStep(at)
      setRunError(error instanceof Error ? error.message : String(error))
      setPhase('interrupted')
    } finally {
      setBusy(false)
    }
  }

  const submitForm = () => {
    setSubmitted(true)
    if (validateCaseName(name)) {
      setFormError(null)
      return
    }
    if (!empty && files.length === 0) {
      setFormError('请选择要导入的文件')
      return
    }
    setFormError(null)
    void run(1)
  }

  const abandon = async () => {
    setBusy(true)
    try {
      const res = await withWriteLock(() => api.deleteWorkspace(caseIdRef.current))
      if (!res.ok) {
        toast('删除未完成，请重试', 'err')
        return
      }
      if (res.failed_sessions > 0) toast('已放弃导入，但部分会话清理失败；核心侧栏将在下次刷新时更新', 'err')
      else toast('已放弃导入，工作区已删除，核心侧栏将在下次刷新时更新')
      onClose()
    } catch (error) {
      if (error instanceof ApiError && error.status === 404) {
        // 工作区本就没建起来：没有可放弃的中间态
        toast('已放弃导入')
        onClose()
        return
      }
      if (error instanceof ApiError && error.status === 409) {
        toast('请先停止进行中的任务', 'err')
        return
      }
      toast(`放弃失败：${error instanceof Error ? error.message : String(error)}`, 'err')
    } finally {
      setBusy(false)
    }
  }

  /* ── 关闭语义（设计 §5.1 中断弹层不可逃避） ──────────────
   * 表单 / 完成态：真关闭（尚无中间态或登记已完成）；
   * running / interrupted：工作区可能已建而③未完成，关闭即留孤儿目录 →
   * 转中断态展示，只留「放弃 / 续传」二选一，不真正关闭。 */
  const requestClose = () => {
    if (phase === 'form' || phase === 'done') {
      onClose()
      return
    }
    setFailedStep(null)
    setRunError('')
    setPhase('interrupted')
  }

  /* ── 渲染 ─────────────────────────────────────────────── */

  const stepsBar = (
    <div className="flex gap-2">
      {([1, 2, 3] as Step[]).map((index) => {
        const skippedStep = empty && index === 2
        const state = skippedStep
          ? 'muted'
          : failedStep === index
            ? 'failed'
            : step > index || (phase === 'done' && step >= index)
              ? 'done'
              : step === index && phase === 'running'
                ? 'active'
                : 'idle'
        const tone =
          state === 'failed'
            ? 'bg-[var(--legal-danger-bg)] text-[var(--legal-danger)]'
            : state === 'done'
              ? 'bg-[var(--legal-success-soft)] text-[var(--legal-success)]'
              : state === 'active'
                ? 'bg-[var(--legal-accent-soft)] text-[var(--legal-accent,#0057ff)]'
                : 'bg-[var(--legal-surface-2)] text-[var(--legal-text-3)]'
        return (
          <div
            key={index}
            className={`flex-1 rounded-[var(--radius-control)] px-2 py-1.5 text-center text-[length:var(--fs-xs)] ${tone}`}
          >
            {skippedStep ? '② 跳过（空案件）' : STEP_LABELS[index]}
          </div>
        )
      })}
    </div>
  )

  return (
    <CaseModal
      title={empty ? '新建空案件' : '导入案件'}
      onClose={requestClose}
      maxWidth={620}
      dismissable={phase === 'form' || phase === 'done' || phase === 'running'}
    >
      {phase === 'form' && (
        <div className="flex flex-col gap-3">
          <label className="flex flex-col gap-1">
            <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">案件名</span>
            <input
              value={name}
              onChange={(event) => {
                setName(event.target.value)
                setFormError(null)
              }}
              placeholder="例如：合成演示案件服务合同纠纷"
              className={showNameError ? inputDanger : input}
              autoFocus
            />
            {showNameError ? (
              <span className="text-[length:var(--fs-xs)] text-[var(--legal-danger)]">{showNameError}</span>
            ) : (
              <span className={muted}>中文 / 字母 / 数字 / 空格 / _ / -，≤64 字符</span>
            )}
          </label>

          <label className="flex flex-col gap-1">
            <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">案由（可空）</span>
            <input
              value={cause}
              onChange={(event) => setCause(event.target.value)}
              placeholder="例如：服务合同纠纷"
              className={input}
            />
          </label>

          {/* §5.6 案件类别：AI 任务按类别绑定专家（映射见 data/expert.ts） */}
          <label className="flex flex-col gap-1">
            <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">案件类型</span>
            <select
              value={caseType}
              onChange={(event) => setCaseType(event.target.value)}
              className={input}
              aria-label="案件类型"
            >
              {CASE_CATEGORIES.map((category) => (
                <option key={category} value={category}>
                  {category}
                </option>
              ))}
            </select>
            <span className={muted}>AI 任务按此绑定对应领域专家</span>
          </label>

          {!empty && (
            <div className="flex flex-col gap-2">
              <span className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">
                资料（保留原文件夹层级）
              </span>
              <div className="flex gap-2">
                <label className={`${btn} cursor-pointer`}>
                  <span className="flex items-center gap-1.5">
                    <FileUp size={14} aria-hidden="true" /> 选择文件
                  </span>
                  <input
                    type="file"
                    multiple
                    hidden
                    onChange={(event) => {
                      pickFiles(event.target.files)
                      event.target.value = ''
                    }}
                  />
                </label>
                <label className={`${btn} cursor-pointer`}>
                  <span className="flex items-center gap-1.5">
                    <FolderUp size={14} aria-hidden="true" /> 选择文件夹
                  </span>
                  <input
                    type="file"
                    multiple
                    hidden
                    // 保留目录层级（浏览器扩展属性，React 类型未收录）
                    {...({ webkitdirectory: '' } as Record<string, string>)}
                    onChange={(event) => {
                      pickFiles(event.target.files)
                      event.target.value = ''
                    }}
                  />
                </label>
                {files.length > 0 && (
                  <span className="self-center text-[length:var(--fs-xs)] text-[var(--legal-text-2)]">
                    已选 {files.length} 个文件
                  </span>
                )}
              </div>
              {files.length > 0 && (
                <ul className="max-h-28 overflow-y-auto rounded-[var(--radius-control)] bg-[var(--legal-surface-2)] px-3 py-2 text-[length:var(--fs-xs)] text-[var(--legal-text-2)]">
                  {files.map((item) => (
                    <li key={item.relativeName} className="truncate">
                      · {item.relativeName}
                    </li>
                  ))}
                </ul>
              )}
              <p className="rounded-[var(--radius-control)] bg-[var(--legal-warn-bg)] px-3 py-2 text-[length:var(--fs-xs)] text-[var(--legal-warn-text)]">
                AI 识别会将材料内容发送至 AI 服务。
              </p>
            </div>
          )}

          {formError && (
            <p className="text-[length:var(--fs-xs)] text-[var(--legal-danger)]">{formError}</p>
          )}

          <div className="mt-1 flex justify-end gap-2">
            <button type="button" className={btn} onClick={onClose}>
              取消
            </button>
            <button
              type="button"
              className={btnPrimary}
              onClick={submitForm}
              disabled={busy || validateCaseName(name) !== null}
            >
              {empty ? '创建案件' : '开始导入'}
            </button>
          </div>
        </div>
      )}

      {phase === 'running' && (
        <div className="flex flex-col gap-3">
          {stepsBar}
          <p className="text-[length:var(--fs-sm)] text-[var(--legal-text-2)]">
            {step === 1 && `创建工作区 ${caseIdRef.current}…`}
            {step === 2 && `上传 ${files.length} 个文件到 materials/，保留层级…`}
            {step === 3 && '完成登记并核对资料…'}
          </p>
        </div>
      )}

      {phase === 'interrupted' && (
        <div className="flex flex-col gap-3">
          {stepsBar}
          <div className="rounded-[var(--radius-control)] bg-[var(--legal-danger-bg)] px-3 py-2 text-[length:var(--fs-sm)] text-[var(--legal-danger)]">
            <p>
              {failedStep ? `第${failedStep}步失败：${runError}` : '导入尚未完成'}
            </p>
            {failedStep === 3 && (
              <p className="mt-1 text-[length:var(--fs-xs)]">
                登记未完成，数据无损坏；工作区已建、文件已上传，看板不显示此案件。
              </p>
            )}
          </div>
          {skipped.length > 0 && (
            <ul className="max-h-28 overflow-y-auto rounded-[var(--radius-control)] bg-[var(--legal-surface-2)] px-3 py-2 text-[length:var(--fs-xs)] text-[var(--legal-text-2)]">
              {skipped.map((item) => (
                <li key={`${item.code}:${item.name}`}>
                  <span className="mono text-[var(--legal-danger)]">{item.code}</span> · {item.name}
                </li>
              ))}
            </ul>
          )}
          <div className="flex justify-end gap-2">
            <button type="button" className={btn} onClick={() => void abandon()} disabled={busy}>
              {busy ? '处理中…' : '放弃（删除已建工作区）'}
            </button>
            <button
              type="button"
              className={btnPrimary}
              onClick={() => void run(failedStep ?? step)}
              disabled={busy}
            >
              续传 · 从第{failedStep ?? step}步重试
            </button>
          </div>
        </div>
      )}

      {phase === 'done' && (
        <div className="flex flex-col gap-3">
          {stepsBar}
          <p className="flex items-center gap-2 rounded-[var(--radius-control)] bg-[var(--legal-success-soft)] px-3 py-2 text-[length:var(--fs-sm)] text-[var(--legal-success)]">
            <Check size={14} aria-hidden="true" />
            导入完成：登记 {registered} 份资料{skipped.length > 0 ? `，跳过 ${skipped.length} 个` : ''}。
          </p>
          <div className="flex justify-end">
            <button type="button" className={btnPrimary} onClick={() => onOpenCase(caseIdRef.current)}>
              进入案件
            </button>
          </div>
        </div>
      )}
    </CaseModal>
  )
}
