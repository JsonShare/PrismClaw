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
 * 避免工作区回落逻辑把用户原会话清空。
 */

export interface HandoffPayload {
  /** 域名（与 domains.yaml 一致）：提交时校验非空，也用于排错 */
  domainKey: string
  /** 已组装好的纯文本；核心不改写 */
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
  skillIds?: string[]
  /** 为真时核心落地后走发送按钮同一链路直接发送；缺省为 false（仅预填）。未就绪时等待 WS ready。 */
  autoSend?: boolean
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
      reason: 'skill-load-failed' | 'session-create-failed'
    }
  | {
      status: 'cancelled'
      reason: 'superseded' | 'context-changed'
    }

export interface HandoffResult {
  accepted: boolean
  reason?: string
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
  if (listeners.size === 0) {
    return { accepted: false, reason: 'no-consumer' }
  }

  const next = { ...payload, text, files, autoSend: payload.autoSend === true }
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
