import { ErrorBoundary } from '../../../components/ui/ErrorBoundary'
import { ChatHeader } from '../../../components/chat/ChatHeader'
import ChatArea from '../../../components/chat/ChatArea'
import type { ReferenceSource, Workspace } from '../../../types'
import type { ComposerPrefill } from '../../../types/chat'
import type { ConversationController } from '../../../hooks/chat/useConversationController'
import type { ReactNode, RefObject } from 'react'
import type { RichInputHandle } from '../../../components/chat/RichInput'

interface ChatSectionProps {
  sidebarCollapsed: boolean
  onToggleSidebar: () => void
  onNewSession: () => void
  title: string
  isLanding: boolean
  showPanelButton: boolean
  taskFilesOpen: boolean
  onTogglePanel: () => void
  onOpenTrajectory?: () => void
  /** 透传给 ChatHeader 的左侧插槽（如交接返回按钮） */
  headerLeft?: ReactNode
  token: string
  workspaceId: string
  layout: 'landing' | 'default'
  workspaces: Workspace[]
  onSelectWorkspace: (id: string) => void
  onCreateServerWorkspace: (name: string) => Promise<void>
  onUploadServerFiles: (files: File[]) => Promise<void>
  onRemoveServerWorkspace: (id: string) => Promise<{ ok: boolean; failedSessions?: number }>
  onRenameServerWorkspace?: (id: string, name: string) => Promise<void>
  isWorkspacesLoading: boolean
  onOpenSource?: (source: ReferenceSource) => void
  conversationId: string
  // 会话级状态/动作不再逐层透传：ChatArea 自行订阅 store，交互统一走 controller。
  controller: ConversationController
  prefillInput: ComposerPrefill | null
  /** 预填被 ChatArea 消费后回调；nonce 防止旧异步任务清掉新预填。 */
  onPrefillConsumed?: (nonce?: number) => void
  onOpenFilePreview: (path: string) => void
  showLandingHome: boolean
  /** 由 ChatPage 持有：右栏段落引用要把 doc chip 插进输入框（§16.4 落点 5） */
  editorRef: RefObject<RichInputHandle | null>
}

export function ChatSection(props: ChatSectionProps) {
  return (
    <div className="flex-1 min-w-0 min-h-0 flex flex-col relative app-panel">
      <ChatHeader
        sidebarCollapsed={props.sidebarCollapsed}
        onToggleSidebar={props.onToggleSidebar}
        onNewSession={props.onNewSession}
        title={props.title}
        isLanding={props.isLanding}
        showPanelButton={props.showPanelButton}
        taskFilesOpen={props.taskFilesOpen}
        onTogglePanel={props.onTogglePanel}
        onOpenTrajectory={props.onOpenTrajectory}
        headerLeft={props.headerLeft}
      />

      <ErrorBoundary>
        <ChatArea
          token={props.token}
          workspaceId={props.workspaceId}
          layout={props.layout}
          workspaces={props.workspaces}
          onSelectWorkspace={props.onSelectWorkspace}
          onCreateServerWorkspace={props.onCreateServerWorkspace}
          onUploadServerFiles={props.onUploadServerFiles}
          onRemoveServerWorkspace={props.onRemoveServerWorkspace}
          onRenameServerWorkspace={props.onRenameServerWorkspace}
          isWorkspacesLoading={props.isWorkspacesLoading}
          onOpenSource={props.onOpenSource}
          conversationId={props.conversationId}
          controller={props.controller}
          prefillInput={props.prefillInput}
          onPrefillConsumed={props.onPrefillConsumed}
          onOpenFilePreview={props.onOpenFilePreview}
          editorRef={props.editorRef}
        />
      </ErrorBoundary>
    </div>
  )
}
