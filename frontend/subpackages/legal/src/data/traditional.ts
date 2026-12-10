import {
  ArrowLeftRight,
  ArrowUpFromLine,
  BookOpen,
  CalendarClock,
  CircleArrowUp,
  FileCheck2,
  FilePen,
  Files,
  Flag,
  FolderLock,
  FolderSearch,
  Gavel,
  HandCoins,
  HeartHandshake,
  History,
  Landmark,
  ListChecks,
  LockKeyhole,
  Mail,
  FileSignature,
  FileText,
  Scale,
  Search,
  Users,
  Wallet,
  MessageSquareReply,
  MessagesSquare,
  OctagonAlert,
  PenLine,
  Presentation,
  RefreshCcw,
  ScrollText,
  ShieldAlert,
  type LucideIcon,
} from 'lucide-react'

/**
 * 传统文书目录。
 *
 * 与原型（`docs/design/法律文书起草_界面还原原型.html`）逐项对齐；差异只有一处：
 * 原型用参照站导出的 PNG 图标，这里改用 `lucide-react`——原因是那些 PNG 是
 * 参照站的素材，直接拷进产品有版权风险，且位图在暗色主题下发灰。
 * 规范 §5.3 也要求域内图标统一走 lucide。
 *
 * ## 图标为什么带色
 *
 * 卡片数量增加后更需要分类锚点，避免扫视时逐张读文字。
 * 这里给每个分类一个独立色相，
 * 具体色值由 CSS 变量 `--tone-*` 控制，暗色主题自动转成低饱和深底 + 亮图标。
 * 图标本身也按语义重选：反诉用左右互换、代理词用讲台、管辖异议用旗帜，
 * 不再用「循环箭头 / 显示器 / 指南针」这类只形似不达意的图形。
 */

export type TraditionalCategory = 'all' | 'first' | 'second' | 'retry' | 'exec' | 'client' | 'preserve' | 'procedure' | 'family' | 'labor' | 'debt' | 'contract'

interface TraditionalCategoryDef {
  key: TraditionalCategory
  label: string
}

export const TRADITIONAL_CATEGORIES: TraditionalCategoryDef[] = [
  { key: 'all', label: '全部' },
  { key: 'first', label: '一审文书' },
  { key: 'second', label: '二审文书' },
  { key: 'retry', label: '再审文书' },
  { key: 'exec', label: '执行文书' },
  { key: 'client', label: '客户文书' },
  { key: 'preserve', label: '保全文书' },
  { key: 'procedure', label: '程序申请' },
  { key: 'family', label: '婚姻家事' },
  { key: 'labor', label: '劳动用工' },
  { key: 'debt', label: '债务处理' },
  { key: 'contract', label: '常用合同' },
]

/** 卡片图标的色相分组。 */
export type IconTone = Exclude<TraditionalCategory, 'all'>

interface TraditionalDocType {
  name: string
  desc: string
  /** 分类；卡片只在 `all` 之外归类，`all` 是 tab 用的伪分类 */
  category: Exclude<TraditionalCategory, 'all'>
  icon: LucideIcon
}

export const TRADITIONAL_DOC_TYPES: TraditionalDocType[] = [
  // ── 一审 ──
  { name: '自由起草', desc: '灵活起草各类法律文书', category: 'first', icon: PenLine },
  { name: '民事起诉状', desc: '高效生成民事起诉状', category: 'first', icon: FilePen },
  { name: '民事答辩状（一审）', desc: '针对回应原告诉讼请求', category: 'first', icon: MessageSquareReply },
  { name: '民事代理词（一审）', desc: '清晰呈现一审代理意见', category: 'first', icon: Presentation },
  { name: '民事反诉状', desc: '专业生成民事反诉状', category: 'first', icon: ArrowLeftRight },
  { name: '行政起诉状', desc: '高效生成行政起诉状', category: 'first', icon: Landmark },
  { name: '行政复议申请书', desc: '精准启动行政复议程序', category: 'first', icon: RefreshCcw },
  { name: '刑事自诉状', desc: '快速生成刑事自诉文书', category: 'first', icon: ShieldAlert },
  { name: '管辖权异议申请书', desc: '专业提出管辖权异议', category: 'first', icon: Flag },
  { name: '延期举证申请书', desc: '专业提出延期举证申请', category: 'first', icon: CalendarClock },
  { name: '证据清单', desc: '清晰呈现证据', category: 'first', icon: ListChecks },
  // ── 二审 ──
  { name: '民事答辩状（二审）', desc: '针对回应上诉人上诉请求', category: 'second', icon: MessagesSquare },
  { name: '民事上诉状', desc: '针对一审判决提起上诉', category: 'second', icon: CircleArrowUp },
  { name: '民事代理词（二审）', desc: '清晰呈现二审代理意见', category: 'second', icon: BookOpen },
  { name: '行政上诉状', desc: '针对行政一审判决提起上诉', category: 'second', icon: ArrowUpFromLine },
  // ── 再审 ──
  { name: '民事再审申请书', desc: '精准启动民事再审程序', category: 'retry', icon: History },
  // ── 执行 ──
  { name: '执行申请书', desc: '快速提出执行申请', category: 'exec', icon: Gavel },
  { name: '强制执行异议申请书', desc: '快速提出强制执行异议申请', category: 'exec', icon: OctagonAlert },
  // ── 客户 ──
  { name: '律师函', desc: '正式函告立场态度', category: 'client', icon: Mail },
  { name: '法律意见书（民事）', desc: '清晰呈现民事法律意见', category: 'client', icon: ScrollText },
  { name: '法律意见书（非诉）', desc: '清晰呈现非诉法律意见', category: 'client', icon: FileCheck2 },
  // ── 保全 ──
  { name: '诉前财产保全申请书', desc: '诉前申请防止财产转移', category: 'preserve', icon: FolderLock },
  { name: '诉前证据保全申请书', desc: '诉前申请固定关键证据', category: 'preserve', icon: FolderSearch },
  { name: '诉中财产保全申请书', desc: '诉讼中申请防止财产转移', category: 'preserve', icon: LockKeyhole },
  { name: '诉中证据保全申请书', desc: '诉讼中申请固定关键证据', category: 'preserve', icon: Files },
  // ── 执行补充 ──
  { name: '恢复执行申请书', desc: '发现财产后申请恢复执行', category: 'exec', icon: History },
  { name: '变更申请执行人申请书', desc: '债权受让后申请变更主体', category: 'exec', icon: ArrowLeftRight },
  // ── 程序申请 ──
  { name: '支付令申请书', desc: '申请督促债务人履行债务', category: 'procedure', icon: ScrollText },
  { name: '撤诉申请书', desc: '申请撤回已提起的诉讼', category: 'procedure', icon: FileCheck2 },
  { name: '调查取证申请书', desc: '申请法院调查收集证据', category: 'procedure', icon: FolderSearch },
  { name: '证人出庭作证申请书', desc: '申请通知证人出庭作证', category: 'procedure', icon: Presentation },
  { name: '司法鉴定申请书', desc: '申请专门性问题鉴定', category: 'procedure', icon: Search },
  { name: '诉讼费缓减免申请书', desc: '申请缓交、减交或免交诉讼费', category: 'procedure', icon: Wallet },
  // ── 婚姻家事 ──
  { name: '婚前财产协议', desc: '明确婚前财产与债务归属', category: 'family', icon: HeartHandshake },
  { name: '婚内财产协议', desc: '约定婚内财产与债务安排', category: 'family', icon: HeartHandshake },
  { name: '抚养权变更协议', desc: '协商变更子女抚养安排', category: 'family', icon: Users },
  { name: '自书遗嘱', desc: '整理个人财产继承意愿', category: 'family', icon: BookOpen },
  // ── 劳动用工 ──
  { name: '劳动仲裁申请书', desc: '申请劳动仲裁与主张权益', category: 'labor', icon: Scale },
  { name: '解除劳动关系通知书', desc: '明确解除理由与交接安排', category: 'labor', icon: FileSignature },
  // ── 债务处理 ──
  { name: '征信异议申请书', desc: '对错误征信信息提出异议', category: 'debt', icon: FilePen },
  { name: '协商还款申请书', desc: '说明困难并提出还款方案', category: 'debt', icon: HandCoins },
  { name: '解除限制消费令申请书', desc: '申请解除限制消费措施', category: 'debt', icon: CircleArrowUp },
  // ── 常用合同 ──
  { name: '买卖合同', desc: '约定标的、价款与交付验收', category: 'contract', icon: FileText },
  { name: '借款合同', desc: '明确借款、利息与还款安排', category: 'contract', icon: HandCoins },
  { name: '借据（借条）', desc: '确认借款交付与还款期限', category: 'contract', icon: FileSignature },
]

/** 无填空模板、完全靠用户自述的文书 */
export const FREE_DRAFT_DOC = '自由起草'
