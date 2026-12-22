/**
 * 业务域 → 核心：交接通道（handoff）
 *
 * 业务域页面收集完内容后，需要交给核心的会话/任务页继续执行（例如「文书起草页
 * 填完 → 去新建任务页生成」）。域**不得**直接写核心 store：store 的字段形状是
 * 内部实现，改名或搬迁时域侧不会报错、只会静默失效（点了按钮没反应，也没有日志）。
 *
 * 这是一条**一次性消费队列**：域 `submitHandoff`，核心 `subscribeHandoff` 注册回调，
 * 回调里 `consumeHandoff` 取走。与 nav-bus 同构的只是「模块级状态 + 订阅、无 React
 * 依赖」，但本通道**不能**用 `useSyncExternalStore` 把队列建模成 React 状态：取走时
 * 状态变化会触发 effect cleanup，而消费逻辑里的异步过滤因此被取消。2026-12-02 阶段 0
 * 运行时探针实测：只要 `skillIds` 非空，autoSend 的 prefill 必被整体丢弃。正确模型是
 * 事件订阅回调，不是订阅状态。
 *
 * 规范见 docs/architecture/biz_domain/domain-package-template.md §5.6。
 *
 * **落盘归属（R4）**：域**不上传**文件。附件以浏览器 `File` 引用交给核心，核心在
 * 「会话绑定的工作区」里上传落盘。曾经约定域先上传再把 `FileBlock.path` 交接过来，
 * 但文件落点由域决定时，一旦域与核心的工作区不一致，附件就落在别的根下——后端按
 * 会话工作区解析后指向不存在的目录，模型报 `file not found`（2026-12-04 线上故障）。
 * 工作区必须是契约的一部分，且上传必须发生在核心侧。
 *
 * 字段只保留**真有消费方**的：`text` / `files` / `workspaceId` / `expertId`
 * / `skillIds` / `autoSend` 由 `ChatPage` 消费；`domainKey` 用于提交校验与排错；
 * `onComplete` 供业务域按需接收会话定位信息或失败/取消终态。
 * 需求里写的 `auto_send` 就是这里的 `autoSend`：按项目驼峰规范统一命名，
 * 不保留 snake_case 别名——两个名字并存必然出现「传了不生效」的静默失败。
 * `workspaceId` 由核心用于建会话请求，并在提交点切到该工作区；异步等待期间不提前切，
 * 也不提前离开来源页，避免失败后用户输入随组件卸载丢失。
 */

import { attachmentBlockReason } from '../lib/chat/attachments'

export { attachmentBlockReason } from '../lib/chat/attachments'

export interface HandoffPayload {
  /** 域名（与 domains.yaml 一致）：提交时校验非空，也用于排错 */
  domainKey: string
  /** 域组装的任务描述；核心仅在有技能时前置技能卡片标记 */
  text: string
  /**
   * 域侧已选好、尚未落盘的文件（浏览器 `File` 实例）。
   * 核心负责上传到「会话绑定的工作区」，并在上传完成后转成 `FileBlock` 随消息发出。
   */
  files?: File[]
  /**
   * 目标任务工作区 id。核心按该工作区建会话，并在提交点切换过去。
   * 缺省 = 核心当前工作区（跟随用户上下文）。
   */
  workspaceId?: string
  /** 核心只校验存在性，不解释语义 */
  expertId?: string | null
  /** 显式指定的技能必须全部可用；目录加载失败或缺项时核心取消交接，不过滤后继续。 */
  skillIds?: string[]
  /** 为真时核心落地后走发送按钮同一链路直接发送；缺省为 false（仅预填）。未就绪时等待 WS ready。 */
  autoSend?: boolean
  /** 为真时核心在新任务页顶栏显示「返回来源工作台」按钮；缺省为 false。仅控制导航显隐，不含业务语义。 */
  back?: boolean
  /** 核心建会话并完成提交、失败或取消时回调一次；业务域按需消费。 */
  onComplete?: (result: HandoffCompletion) => void
}

export type HandoffCompletion =
  | {
      status: 'committed'
      sessionId: string
      workspaceId: string
      title: string
    }
  | {
      status: 'failed'
      reason: 'expert-unavailable' | 'skill-load-failed' | 'session-create-failed'
    }
  | {
      status: 'cancelled'
      reason: 'superseded' | 'context-changed'
    }

export interface HandoffResult {
  accepted: boolean
  reason?: string
}

export interface HandoffContextSnapshot {
  activeSection: string
  activeWorkspaceId: string
  activeConvId: string | null
  domainKey: string | null
  domainPage: string | null
  domainNavNonce: number
}

/** 异步建会话期间，用户是否仍停在发起交接的同一上下文。 */
export function isHandoffContextCurrent(
  initial: HandoffContextSnapshot,
  current: HandoffContextSnapshot,
): boolean {
  if (
    current.activeSection !== initial.activeSection ||
    current.activeWorkspaceId !== initial.activeWorkspaceId ||
    current.activeConvId !== initial.activeConvId
  ) return false
  if (!initial.activeSection.startsWith('domain:')) return true
  return current.domainKey === initial.domainKey
    && current.domainPage === initial.domainPage
    && current.domainNavNonce === initial.domainNavNonce
}

export interface SkillCatalogPackage {
  skills: Array<{ id: string }>
}

export type HandoffSkillValidation =
  | { valid: true; skillIds: string[] }
  | { valid: false; missingSkillIds: string[] }

export interface HandoffExpertState {
  expert_id: string | null
  unavailable_reason?: string | null
}

export type HandoffExpertValidation =
  | { valid: true }
  | { valid: false; actualExpertId: string | null; reason: string | null }

/**
 * 域显式指定的技能是执行契约的一部分，不能过滤后静默继续。
 * 例如合同审查依赖技能 frontmatter 激活交付契约；缺技能但仍建会话，
 * 会让页面承诺的结构化交付与终态门禁一起消失。
 */
export function validateHandoffSkillIds(
  requested: readonly string[],
  packages: readonly SkillCatalogPackage[],
): HandoffSkillValidation {
  const skillIds = [...new Set(requested)]
  const available = new Set(packages.flatMap((pkg) => pkg.skills.map((skill) => skill.id)))
  const missingSkillIds = skillIds.filter((id) => !available.has(id))
  return missingSkillIds.length > 0
    ? { valid: false, missingSkillIds }
    : { valid: true, skillIds }
}

/**
 * POST /api/sessions 对无效 expert_id 有“降级标准模式”的推荐项兜底。
 * 域 handoff 是显式执行路由，必须核对返回状态，不能沿用该静默降级。
 */
export function validateHandoffExpert(
  requestedExpertId: string | null | undefined,
  state: HandoffExpertState | undefined,
): HandoffExpertValidation {
  if (!requestedExpertId) return { valid: true }
  if (state?.expert_id === requestedExpertId && !state.unavailable_reason) {
    return { valid: true }
  }
  return {
    valid: false,
    actualExpertId: state?.expert_id ?? null,
    reason: state?.unavailable_reason ?? null,
  }
}

let pending: HandoffPayload | null = null
const listeners = new Set<() => void>()

function emit() {
  for (const fn of [...listeners]) {
    try {
      fn()
    } catch {
      // 单个消费者异常不能阻断其它消费者。
    }
  }
}

function notifyComplete(payload: HandoffPayload | null, result: HandoffCompletion): void {
  try {
    payload?.onComplete?.(result)
  } catch {
    // 业务域回调异常不能反向破坏核心交接。
  }
}

/** 核心注册一次性消费回调；返回取消订阅函数。 */
export function subscribeHandoff(listener: () => void): () => void {
  listeners.add(listener)
  return () => {
    listeners.delete(listener)
  }
}

/**
 * 域调用：把待办交给核心。同步返回是否受理，不抛异常。
 * 校验失败时返回 `{ accepted: false, reason }`，域据此给出用户可理解的出口。
 */
export function submitHandoff(payload: HandoffPayload): HandoffResult {
  const text = (payload.text ?? '').trim()
  const files = payload.files ?? []

  if (!text && files.length === 0) {
    return { accepted: false, reason: 'empty-content' }
  }
  if (!payload.domainKey) {
    return { accepted: false, reason: 'missing-domain-key' }
  }
  if (files.some((file) => typeof File === 'undefined' || !(file instanceof File))) {
    return { accepted: false, reason: 'invalid-files' }
  }
  const attachmentReason = attachmentBlockReason(files)
  if (attachmentReason) {
    return { accepted: false, reason: attachmentReason }
  }
  if (listeners.size === 0) {
    return { accepted: false, reason: 'no-consumer' }
  }

  const next = {
    ...payload,
    text,
    files,
    autoSend: payload.autoSend === true,
    back: payload.back === true,
  }
  if (pending) notifyComplete(pending, { status: 'cancelled', reason: 'superseded' })
  pending = next
  emit()
  return { accepted: true }
}

/**
 * 核心调用：一次性取走，取完即清。
 *
 * 这里**不再 emit**：订阅者已在 `submitHandoff` 的 emit 中被通知；取走时再 emit 只会
 * 让同一批 listener 空转一次，更关键的是曾让 `useSyncExternalStore` 的快照变化触发
 * effect cleanup，取消掉消费逻辑里的异步过滤（阶段 0 探针实证的 P0）。
 */
export function consumeHandoff(): HandoffPayload | null {
  const req = pending
  pending = null
  return req
}
