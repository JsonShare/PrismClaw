/**
 * 法律离线工具 —— 纯前端计算，不联网、不上传、不调后端。
 *
 * ## 为什么全是本地计算
 *
 * 这些工具的输入是用户的标的额、工资、还款记录，属于案件敏感信息。
 * 一旦走服务端，就要处理日志脱敏、留存时长、跨租户隔离；而这些计算
 * 本身是纯算术，没有任何一步需要网络。所以边界定为：**一个 fetch 都没有**。
 *
 * ## 数据时效
 *
 * 只做「法条本身固定」的计算：收费标准（2007 年国务院令 481 号）、
 * 经济补偿规则（劳动合同法第 47 条）、风险代理上限（司发通〔2021〕87 号）、
 * 债之冲抵顺序（民法典第 561 条）。这些不随年份变化。
 *
 * 刻意**不做**的两个：
 *   - LPR 利息：LPR 每月 20 日报价，写死的数据一个月就过期，误用代价高。
 *   - 法定期间推算：必须依赖国务院年度节假日与调休安排，同样会过期。
 * 宁可少一个工具，也不给一个会算错的结果。
 *
 * ## 每个结果都要可复核
 *
 * 所有计算函数都返回 `steps`（逐段算式），界面上原样展开，
 * 让律师能一眼看出哪一段对不上，而不是只给一个无法验算的总数。
 */

import { useCallback, useMemo, useState } from 'react'
import { ArrowLeft, Calculator, Coins, FileDigit, Percent, Scale, ShieldCheck, Timer, Wallet } from 'lucide-react'
import {
  calcDeposit,
  calcPenaltyAdjust,
  calcSimpleInterest,
} from '../lib/tools/breach'
import { calcDelayInterest } from '../lib/tools/delayInterest'
import { calcReferenceFee, calcRiskAgencyCap, RISK_AGENCY_FORBIDDEN } from '../lib/tools/lawyerFee'
import {
  applyHalfFee,
  calcAppealFee,
  calcExecutionFee,
  calcFeeShare,
  calcPreservationFee,
  calcPropertyFee,
  HALF_REASONS,
  type HalfReason,
} from '../lib/tools/litigationFee'
import { calcOffset, type Repayment } from '../lib/tools/offset'
import { sanitizeAmountInput, toChineseReadout, toLegalRmbUppercase } from '../lib/tools/rmbUpper'
import { calcSeverance, type SeveranceKind } from '../lib/tools/severance'

type ToolKey =
  | 'rmb'
  | 'litigation'
  | 'severance'
  | 'lawyerfee'
  | 'offset'
  | 'delay'
  | 'breach'
  | 'interest'

interface ToolDef {
  key: ToolKey
  title: string
  desc: string
  icon: typeof Calculator
  /** 与文书起草卡片同一套色相（见 legal.css 的 .tone--*） */
  tone: 'first' | 'second' | 'retry' | 'exec' | 'client' | 'preserve'
}

/** Tab 分组：按「算钱 / 算标准 / 算抵充」三类，和工具本身的法规来源一致。
 *  最前面加「全部」，与文书起草页的分类栏一致——进页就能看到全部工具，
 *  不必先猜某个工具属于哪一类。 */
const CATEGORIES: { key: string; label: string; tools: ToolDef[] }[] = [
  {
    key: 'all',
    label: '全部',
    tools: [],
  },
  {
    key: 'money',
    label: '金额与费用',
    tools: [
      { key: 'rmb', title: '金额大写转换', desc: '数字转中文大写金额，符合票据填写规则', icon: FileDigit, tone: 'first' },
      { key: 'litigation', title: '诉讼费用计算', desc: '受理费、保全费、执行费，含减半与二审、费用分担', icon: Scale, tone: 'first' },
      { key: 'delay', title: '迟延履行金', desc: '加倍部分债务利息，日万分之一点七五', icon: Timer, tone: 'exec' },
    ],
  },
  {
    key: 'labor',
    label: '劳动与律师费',
    tools: [
      { key: 'severance', title: '经济补偿金', desc: 'N / N+1 / 2N，含三倍社平与 12 年封顶', icon: Wallet, tone: 'client' },
      { key: 'lawyerfee', title: '律师服务费', desc: '风险代理上限校验与分段参考报价', icon: Coins, tone: 'retry' },
    ],
  },
  {
    key: 'contract',
    label: '违约与利息',
    tools: [
      { key: 'breach', title: '违约责任测算', desc: '定金罚则、违约金调整、约定利率单利', icon: ShieldCheck, tone: 'second' },
      { key: 'interest', title: '约定利率利息', desc: '按固定年利率算单利本息', icon: Percent, tone: 'second' },
    ],
  },
  {
    key: 'debt',
    label: '债务清偿',
    tools: [
      { key: 'offset', title: '还款抵充', desc: '按民法典第 561 条先费用、后利息、再本金', icon: ShieldCheck, tone: 'preserve' },
    ],
  },
]

const ALL_TOOLS = CATEGORIES.flatMap((c) => c.tools)

/** 金额输入：过滤非法字符，只留数字、小数点和负号。 */
function AmountInput({
  value,
  onChange,
  placeholder,
  suffix = '元',
  id,
  label = '金额',
}: {
  value: string
  onChange: (v: string) => void
  placeholder?: string
  suffix?: string
  id: string
  label?: string
}) {
  return (
    <div className="tl-field">
      <label className="tl-label" htmlFor={id}>
        {label}
      </label>
      <div className="tl-input-wrap">
        <input
          id={id}
          className="tl-input"
          inputMode="decimal"
          value={value}
          placeholder={placeholder ?? '0.00'}
          onChange={(e) => onChange(sanitizeAmountInput(e.target.value))}
        />
        <span className="tl-input-suffix">{suffix}</span>
      </div>
    </div>
  )
}

/** 结果面板：总额 + 逐段算式。 */
function ResultCard({
  total,
  unit = '元',
  steps,
  children,
  label = '计算结果',
}: {
  total: number | null
  unit?: string
  steps: string[]
  children?: React.ReactNode
  label?: string
}) {
  return (
    <div className="tl-result">
      <div className="tl-result__head">
        <span className="tl-result__label">{label}</span>
        <span className="tl-result__value">
          {total === null ? '—' : total.toLocaleString('zh-CN', { maximumFractionDigits: 2 })}
          {total !== null && <em>{unit}</em>}
        </span>
      </div>
      {children}
      {steps.length > 0 && (
        <ol className="tl-steps">
          {steps.map((s, i) => (
            <li key={i}>{s}</li>
          ))}
        </ol>
      )}
    </div>
  )
}

/* ── 1. 金额大写 ── */
function RmbTool() {
  const [raw, setRaw] = useState('')
  const amount = Number(raw)
  const valid = raw !== '' && Number.isFinite(amount)
  return (
    <div className="tl-panel">
      <div className="tl-form">
        <AmountInput id="rmb-amount" value={raw} onChange={setRaw} placeholder="例如 1234.56" />
      </div>
      <ResultCard
        total={valid ? amount : null}
        steps={
          valid
            ? [`财务大写：${toLegalRmbUppercase(amount)}`, `中文读数：${toChineseReadout(amount)}`]
            : []
        }
      />
    </div>
  )
}

/* ── 2. 诉讼费用 ── */
function LitigationTool() {
  const [raw, setRaw] = useState('')
  const [half, setHalf] = useState<HalfReason>('none')
  const [winRatio, setWinRatio] = useState('')
  const amount = Number(raw)
  const valid = raw !== '' && Number.isFinite(amount) && amount >= 0
  const baseProperty = valid ? calcPropertyFee(amount) : null
  const property = baseProperty ? applyHalfFee(baseProperty, half) : null
  const preservation = valid ? calcPreservationFee(amount) : null
  const execution = valid ? calcExecutionFee(amount) : null
  const appeal = valid ? calcAppealFee(amount) : null
  const share =
    property && winRatio !== '' && Number.isFinite(Number(winRatio))
      ? calcFeeShare(property.total, Number(winRatio))
      : null

  return (
    <div className="tl-panel">
      <div className="tl-form">
        <AmountInput id="lit-amount" value={raw} onChange={setRaw} placeholder="诉讼请求金额" />
        <div className="tl-field">
          <span className="tl-label">受理费减半情形</span>
          <div className="tl-chips">
            {HALF_REASONS.map((h) => (
              <button
                key={h.key}
                type="button"
                className={`tl-chip${half === h.key ? ' is-active' : ''}`}
                onClick={() => setHalf(h.key)}
              >
                {h.label}
              </button>
            ))}
          </div>
        </div>
      </div>
      <div className="tl-split">
        <div className="tl-sub">
          <h3 className="tl-sub__title">案件受理费</h3>
          <ResultCard total={property?.total ?? null} steps={property?.steps ?? []} />
        </div>
        <div className="tl-sub">
          <h3 className="tl-sub__title">财产保全费</h3>
          <ResultCard total={preservation?.total ?? null} steps={preservation?.steps ?? []} />
        </div>
        <div className="tl-sub">
          <h3 className="tl-sub__title">申请执行费</h3>
          <ResultCard total={execution?.total ?? null} steps={execution?.steps ?? []} />
        </div>
      </div>

      {valid && (
        <>
          <div className="tl-split">
            <div className="tl-sub">
              <h3 className="tl-sub__title">二审受理费（仅不服部分）</h3>
              <ResultCard total={appeal?.total ?? null} steps={appeal?.steps ?? []} />
            </div>
            <div className="tl-sub">
              <h3 className="tl-sub__title">费用分担（按胜诉比例估算）</h3>
              <div className="tl-form">
                <div className="tl-field">
                  <label className="tl-label" htmlFor="lit-win">
                    原告胜诉比例（%）
                  </label>
                  <div className="tl-input-wrap">
                    <input
                      id="lit-win"
                      className="tl-input"
                      inputMode="decimal"
                      value={winRatio}
                      placeholder="0 – 100"
                      onChange={(e) => setWinRatio(sanitizeAmountInput(e.target.value))}
                    />
                    <span className="tl-input-suffix">%</span>
                  </div>
                </div>
              </div>
              {share ? (
                <ResultCard total={share.defendantBears} steps={share.steps}>
                  <div className="tl-facts">
                    <span>
                      被告负担 <b>{share.defendantBears.toLocaleString('zh-CN')}</b> 元
                    </span>
                    <span>
                      原告负担 <b>{share.plaintiffBears.toLocaleString('zh-CN')}</b> 元
                    </span>
                  </div>
                </ResultCard>
              ) : (
                <div className="tl-result">
                  <div className="tl-result__head">
                    <span className="tl-result__label">被告负担金额</span>
                    <span className="tl-result__value">—</span>
                  </div>
                </div>
              )}
            </div>
          </div>
        </>
      )}
    </div>
  )
}

/* ── 3. 经济补偿 ── */
const SEVERANCE_KINDS: { key: SeveranceKind; label: string; hint: string }[] = [
  { key: 'n', label: 'N 协商一致 / 经济性裁员', hint: '劳动合同法第 46 条情形' },
  { key: 'n_plus_1', label: 'N+1 无过失性辞退', hint: '第 40 条，未提前 30 日通知' },
  { key: 'double_n', label: '2N 违法解除', hint: '第 48 / 87 条' },
]

function SeveranceTool() {
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [wage, setWage] = useState('')
  const [localAvg, setLocalAvg] = useState('')
  const [lastMonth, setLastMonth] = useState('')
  const [kind, setKind] = useState<SeveranceKind>('n')

  const result = useMemo(() => {
    if (!start || !end || !wage) return null
    return calcSeverance({
      startDate: start,
      endDate: end,
      monthlyAvgWage: Number(wage) || 0,
      kind,
      localAvgWage: Number(localAvg) || 0,
      lastMonthWage: Number(lastMonth) || undefined,
    })
  }, [start, end, wage, localAvg, lastMonth, kind])

  return (
    <div className="tl-panel">
      <div className="tl-form">
        <div className="tl-grid2">
          <div className="tl-field">
            <label className="tl-label" htmlFor="sev-start">
              入职日期
            </label>
            <input
              id="sev-start"
              type="date"
              className="tl-input"
              value={start}
              onChange={(e) => setStart(e.target.value)}
            />
          </div>
          <div className="tl-field">
            <label className="tl-label" htmlFor="sev-end">
              解除 / 终止日期
            </label>
            <input
              id="sev-end"
              type="date"
              className="tl-input"
              value={end}
              onChange={(e) => setEnd(e.target.value)}
            />
          </div>
        </div>

        <div className="tl-field">
          <span className="tl-label">解除情形</span>
          <div className="tl-chips">
            {SEVERANCE_KINDS.map((k) => (
              <button
                key={k.key}
                type="button"
                className={`tl-chip${kind === k.key ? ' is-active' : ''}`}
                title={k.hint}
                onClick={() => setKind(k.key)}
              >
                {k.label}
              </button>
            ))}
          </div>
        </div>

        <div className="tl-grid2">
          <AmountInput
            id="sev-wage"
            label="离职前 12 个月月均工资"
            value={wage}
            onChange={setWage}
            placeholder="必填"
            suffix="元/月"
          />
          <AmountInput
            id="sev-avg"
            label="上年度本地职工月平均工资"
            value={localAvg}
            onChange={setLocalAvg}
            placeholder="不填则不封顶"
            suffix="元/月"
          />
        </div>

        {kind === 'n_plus_1' && (
          <AmountInput
            id="sev-last"
            label="上一个月工资（代通知金基数）"
            value={lastMonth}
            onChange={setLastMonth}
            placeholder="不填则用月均工资"
            suffix="元/月"
          />
        )}
      </div>

      {result && !result.valid && <div className="tl-warn">{result.warning}</div>}
      {result?.valid && (
        <ResultCard total={result.total} steps={result.steps}>
          <div className="tl-facts">
            <span>
              补偿月数 <b>{result.nMonths}</b>
            </span>
            <span>
              计薪基数 <b>{result.wageBase.toLocaleString('zh-CN')}</b> 元
            </span>
            {result.cappedByTripleAvg && <span className="tl-facts__flag">触发三倍社平封顶</span>}
            {result.cappedByTwelveYears && <span className="tl-facts__flag">触发 12 年年限封顶</span>}
          </div>
        </ResultCard>
      )}
    </div>
  )
}

/* ── 4. 律师费 ── */
const CASE_TYPES: { key: string; label: string }[] = [
  { key: 'civil_commercial', label: '民商事' },
  { key: 'ip', label: '知识产权' },
  { key: 'criminal', label: '刑事' },
  { key: 'administrative', label: '行政' },
  { key: 'state_compensation', label: '国家赔偿' },
  { key: 'group', label: '群体性诉讼' },
  { key: 'marriage', label: '婚姻继承' },
  { key: 'social_wage', label: '社保/劳动报酬' },
]

function LawyerFeeTool() {
  const [raw, setRaw] = useState('')
  const [caseType, setCaseType] = useState('civil_commercial')
  const [multiplier, setMultiplier] = useState('1')
  const amount = Number(raw)
  const valid = raw !== '' && Number.isFinite(amount) && amount > 0
  const cap = valid ? calcRiskAgencyCap(amount) : null
  const ref = valid ? calcReferenceFee(amount, Number(multiplier) || 1) : null
  const forbidden = RISK_AGENCY_FORBIDDEN[caseType]

  return (
    <div className="tl-panel">
      <div className="tl-form">
        <AmountInput id="fee-amount" value={raw} onChange={setRaw} placeholder="争议标的额" />
        <div className="tl-field">
          <span className="tl-label">案件类型</span>
          <div className="tl-chips">
            {CASE_TYPES.map((t) => (
              <button
                key={t.key}
                type="button"
                className={`tl-chip${caseType === t.key ? ' is-active' : ''}`}
                onClick={() => setCaseType(t.key)}
              >
                {t.label}
              </button>
            ))}
          </div>
        </div>
        {forbidden && <div className="tl-warn">{forbidden}</div>}
        <div className="tl-field">
          <label className="tl-label" htmlFor="fee-mult">
            参考报价系数（地区 / 难度浮动）
          </label>
          <input
            id="fee-mult"
            className="tl-input"
            inputMode="decimal"
            value={multiplier}
            onChange={(e) => setMultiplier(sanitizeAmountInput(e.target.value))}
          />
        </div>
      </div>

      {valid && cap && (
        <div className="tl-split">
          <div className="tl-sub">
            <h3 className="tl-sub__title">风险代理收费上限</h3>
            <ResultCard
              total={forbidden ? null : cap.maxAllowedFee}
              steps={
                forbidden
                  ? ['该案由禁止风险代理，无上限可算']
                  : cap.breakdown.map(
                      (b) => `${b.label}：${b.sliceAmount.toLocaleString('zh-CN')} × 比例 = ${b.maxSliceFee.toFixed(2)} 元`,
                    )
              }
            />
          </div>
          <div className="tl-sub">
            <h3 className="tl-sub__title">分段参考报价（非风险代理）</h3>
            <ResultCard
              total={ref?.total ?? null}
              steps={
                ref?.breakdown.map(
                  (b) => `${b.label}：${b.sliceAmount.toLocaleString('zh-CN')} → ${b.fee.toFixed(2)} 元`,
                ) ?? []
              }
            />
          </div>
        </div>
      )}
    </div>
  )
}

/* ── 5. 还款抵充 ── */
function OffsetTool() {
  const [principal, setPrincipal] = useState('')
  const [expense, setExpense] = useState('')
  const [rate, setRate] = useState('')
  const [basis, setBasis] = useState<365 | 360>(365)
  const [start, setStart] = useState('')
  const [settle, setSettle] = useState('')
  const [rows, setRows] = useState<Repayment[]>([{ date: '', amount: 0 }])

  const updateRow = useCallback((index: number, patch: Partial<Repayment>) => {
    setRows((prev) => prev.map((r, i) => (i === index ? { ...r, ...patch } : r)))
  }, [])

  const result = useMemo(() => {
    if (!principal || !start) return null
    return calcOffset({
      principal: Number(principal) || 0,
      initialExpense: Number(expense) || 0,
      startDate: start,
      annualRatePercent: Number(rate) || 0,
      yearBasis: basis,
      repayments: rows.filter((r) => r.date && r.amount > 0),
      settleDate: settle || undefined,
    })
  }, [principal, expense, start, rate, basis, rows, settle])

  return (
    <div className="tl-panel">
      <div className="tl-form">
        <div className="tl-grid2">
          <AmountInput id="of-principal" label="初始本金" value={principal} onChange={setPrincipal} placeholder="必填" />
          <AmountInput
            id="of-expense"
            label="已欠实现债权费用"
            value={expense}
            onChange={setExpense}
            placeholder="不填为 0"
            suffix="元"
          />
        </div>
        <div className="tl-grid2">
          <div className="tl-field">
            <label className="tl-label" htmlFor="of-start">
              计息起始日
            </label>
            <input id="of-start" type="date" className="tl-input" value={start} onChange={(e) => setStart(e.target.value)} />
          </div>
          <div className="tl-field">
            <label className="tl-label" htmlFor="of-settle">
              核算截止日（可选）
            </label>
            <input
              id="of-settle"
              type="date"
              className="tl-input"
              value={settle}
              onChange={(e) => setSettle(e.target.value)}
            />
          </div>
        </div>
        <div className="tl-grid2">
          <div className="tl-field">
            <label className="tl-label" htmlFor="of-rate">
              年利率（%）
            </label>
            <input
              id="of-rate"
              className="tl-input"
              inputMode="decimal"
              value={rate}
              placeholder="例如 3.65"
              onChange={(e) => setRate(sanitizeAmountInput(e.target.value))}
            />
          </div>
          <div className="tl-field">
            <span className="tl-label">年基数</span>
            <div className="tl-chips">
              {([365, 360] as const).map((b) => (
                <button
                  key={b}
                  type="button"
                  className={`tl-chip${basis === b ? ' is-active' : ''}`}
                  onClick={() => setBasis(b)}
                >
                  {b} 天
                </button>
              ))}
            </div>
          </div>
        </div>

        <div className="tl-field">
          <span className="tl-label">还款记录（按日期自动排序）</span>
          <div className="tl-repay">
            {rows.map((row, i) => (
              <div className="tl-repay__row" key={i}>
                <input
                  type="date"
                  className="tl-input"
                  value={row.date}
                  onChange={(e) => updateRow(i, { date: e.target.value })}
                  aria-label={`第 ${i + 1} 笔还款日期`}
                />
                <div className="tl-input-wrap">
                  <input
                    className="tl-input"
                    inputMode="decimal"
                    placeholder="还款金额"
                    value={row.amount ? String(row.amount) : ''}
                    onChange={(e) => updateRow(i, { amount: Number(sanitizeAmountInput(e.target.value)) || 0 })}
                    aria-label={`第 ${i + 1} 笔还款金额`}
                  />
                  <span className="tl-input-suffix">元</span>
                </div>
                <button
                  type="button"
                  className="tl-repay__del"
                  onClick={() => setRows((prev) => prev.filter((_, idx) => idx !== i))}
                  disabled={rows.length === 1}
                  aria-label="删除这一笔"
                >
                  删除
                </button>
              </div>
            ))}
            <button type="button" className="tl-add" onClick={() => setRows((prev) => [...prev, { date: '', amount: 0 }])}>
              + 添加一笔还款
            </button>
          </div>
        </div>
      </div>

      {result && result.warning && <div className="tl-warn">{result.warning}</div>}
      {result && result.rows.length > 0 && (
        <div className="tl-result">
          <div className="tl-result__head">
            <span className="tl-result__label">剩余债务合计</span>
            <span className="tl-result__value">
              {result.totalRemaining.toLocaleString('zh-CN', { maximumFractionDigits: 2 })}
              <em>元</em>
            </span>
          </div>
          <div className="tl-facts">
            <span>
              剩余本金 <b>{result.finalPrincipal.toLocaleString('zh-CN')}</b>
            </span>
            <span>
              未付利息 <b>{result.finalUnpaidInterest.toLocaleString('zh-CN')}</b>
            </span>
            <span>
              未付费用 <b>{result.finalUnpaidExpense.toLocaleString('zh-CN')}</b>
            </span>
            <span>
              已付合计 <b>{result.totalPaid.toLocaleString('zh-CN')}</b>
            </span>
          </div>

          <div className="tl-table-wrap">
            <table className="tl-table">
              <thead>
                <tr>
                  <th>期次</th>
                  <th>区间</th>
                  <th>天数</th>
                  <th>期初本金</th>
                  <th>本期利息</th>
                  <th>冲费用</th>
                  <th>冲利息</th>
                  <th>冲本金</th>
                  <th>剩余本金</th>
                </tr>
              </thead>
              <tbody>
                {result.rows.map((r) => (
                  <tr key={r.index}>
                    <td>{r.index}</td>
                    <td className="tl-table__date">
                      {r.fromDate} → {r.payDate}
                    </td>
                    <td>{r.days}</td>
                    <td>{r.principalBefore.toLocaleString('zh-CN')}</td>
                    <td>{r.periodInterest.toFixed(2)}</td>
                    <td>{r.paidToExpense.toFixed(2)}</td>
                    <td>{r.paidToInterest.toFixed(2)}</td>
                    <td>{r.paidToPrincipal.toFixed(2)}</td>
                    <td>{r.principalAfter.toLocaleString('zh-CN')}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  )
}

/* ── 6. 迟延履行金 ── */
function DelayTool() {
  const [principal, setPrincipal] = useState('')
  const [due, setDue] = useState('')
  const [pay, setPay] = useState('')
  const result = useMemo(() => {
    if (!principal || !due || !pay) return null
    return calcDelayInterest({ principal: Number(principal) || 0, dueDate: due, payDate: pay })
  }, [principal, due, pay])

  return (
    <div className="tl-panel">
      <div className="tl-form">
        <AmountInput
          id="dl-principal"
          label="未清偿的金钱债务（不含一般利息）"
          value={principal}
          onChange={setPrincipal}
          placeholder="必填"
        />
        <div className="tl-grid2">
          <div className="tl-field">
            <label className="tl-label" htmlFor="dl-due">
              履行期限届满日
            </label>
            <input id="dl-due" type="date" className="tl-input" value={due} onChange={(e) => setDue(e.target.value)} />
          </div>
          <div className="tl-field">
            <label className="tl-label" htmlFor="dl-pay">
              实际履行日 / 计算截止日
            </label>
            <input id="dl-pay" type="date" className="tl-input" value={pay} onChange={(e) => setPay(e.target.value)} />
          </div>
        </div>
      </div>
      {result && !result.valid && <div className="tl-warn">{result.warning}</div>}
      {result?.valid && (
        <ResultCard total={result.amount} steps={result.steps}>
          <div className="tl-facts">
            <span>
              迟延 <b>{result.days}</b> 天
            </span>
            <span>
              日费率 <b>0.000175</b>
            </span>
          </div>
        </ResultCard>
      )}
    </div>
  )
}

/* ── 7. 违约责任测算 ── */
const BREACH_MODES: { key: 'deposit' | 'penalty'; label: string }[] = [
  { key: 'deposit', label: '定金罚则' },
  { key: 'penalty', label: '违约金调整' },
]

function BreachTool() {
  const [mode, setMode] = useState<'deposit' | 'penalty'>('deposit')
  const [contractAmount, setContractAmount] = useState('')
  const [depositAmount, setDepositAmount] = useState('')
  const [breachedBy, setBreachedBy] = useState<'payer' | 'receiver'>('payer')
  const [delivered, setDelivered] = useState(true)
  const [agreedPenalty, setAgreedPenalty] = useState('')
  const [actualLoss, setActualLoss] = useState('')

  const deposit = useMemo(() => {
    if (mode !== 'deposit' || !contractAmount || !depositAmount) return null
    return calcDeposit({
      contractAmount: Number(contractAmount) || 0,
      depositAmount: Number(depositAmount) || 0,
      breachedBy,
      delivered,
    })
  }, [mode, contractAmount, depositAmount, breachedBy, delivered])

  const penalty = useMemo(() => {
    if (mode !== 'penalty' || !agreedPenalty || !actualLoss) return null
    return calcPenaltyAdjust({
      agreedPenalty: Number(agreedPenalty) || 0,
      actualLoss: Number(actualLoss) || 0,
    })
  }, [mode, agreedPenalty, actualLoss])

  return (
    <div className="tl-panel">
      <div className="tl-form">
        <div className="tl-field">
          <span className="tl-label">计算类型</span>
          <div className="tl-chips">
            {BREACH_MODES.map((m) => (
              <button
                key={m.key}
                type="button"
                className={`tl-chip${mode === m.key ? ' is-active' : ''}`}
                onClick={() => setMode(m.key)}
              >
                {m.label}
              </button>
            ))}
          </div>
        </div>

        {mode === 'deposit' ? (
          <>
            <div className="tl-grid2">
              <AmountInput
                id="bd-contract"
                label="主合同标的额"
                value={contractAmount}
                onChange={setContractAmount}
                placeholder="必填"
              />
              <AmountInput
                id="bd-deposit"
                label="约定定金数额"
                value={depositAmount}
                onChange={setDepositAmount}
                placeholder="必填"
              />
            </div>
            <div className="tl-field">
              <span className="tl-label">违约方</span>
              <div className="tl-chips">
                <button
                  type="button"
                  className={`tl-chip${breachedBy === 'payer' ? ' is-active' : ''}`}
                  onClick={() => setBreachedBy('payer')}
                >
                  给付定金方违约
                </button>
                <button
                  type="button"
                  className={`tl-chip${breachedBy === 'receiver' ? ' is-active' : ''}`}
                  onClick={() => setBreachedBy('receiver')}
                >
                  收受定金方违约
                </button>
              </div>
            </div>
            <div className="tl-field">
              <span className="tl-label">定金是否已实际交付</span>
              <div className="tl-chips">
                <button
                  type="button"
                  className={`tl-chip${delivered ? ' is-active' : ''}`}
                  onClick={() => setDelivered(true)}
                >
                  已交付
                </button>
                <button
                  type="button"
                  className={`tl-chip${!delivered ? ' is-active' : ''}`}
                  onClick={() => setDelivered(false)}
                >
                  未交付
                </button>
              </div>
            </div>
          </>
        ) : (
          <div className="tl-grid2">
            <AmountInput
              id="bp-agreed"
              label="约定违约金"
              value={agreedPenalty}
              onChange={setAgreedPenalty}
              placeholder="必填"
            />
            <AmountInput
              id="bp-loss"
              label="实际损失"
              value={actualLoss}
              onChange={setActualLoss}
              placeholder="必填"
            />
          </div>
        )}
      </div>

      {mode === 'deposit' && deposit && !deposit.valid && <div className="tl-warn">{deposit.warning}</div>}
      {mode === 'deposit' && deposit?.valid && (
        <ResultCard total={deposit.penaltyAmount} steps={deposit.steps} label={breachedBy === 'payer' ? '守约方可留存' : '应双倍返还'}>
          <div className="tl-facts">
            <span>
              有效定金 <b>{deposit.effectiveDeposit.toLocaleString('zh-CN')}</b> 元
            </span>
            {deposit.excessAmount > 0 && (
              <span>
                超出 20% <b>{deposit.excessAmount.toLocaleString('zh-CN')}</b> 元
              </span>
            )}
          </div>
        </ResultCard>
      )}

      {mode === 'penalty' && penalty && !penalty.valid && <div className="tl-warn">{penalty.warning}</div>}
      {mode === 'penalty' && penalty?.valid && (
        <ResultCard total={penalty.threshold} steps={penalty.steps} label="「过分高于」临界线">
          <div className="tl-facts">
            <span>
              约定违约金 <b>{Number(agreedPenalty).toLocaleString('zh-CN')}</b> 元
            </span>
            {penalty.excessive && <span className="tl-facts__flag">可请求减少</span>}
          </div>
        </ResultCard>
      )}
    </div>
  )
}

/* ── 8. 约定利率利息 ── */
function InterestTool() {
  const [principal, setPrincipal] = useState('')
  const [rate, setRate] = useState('')
  const [start, setStart] = useState('')
  const [end, setEnd] = useState('')
  const [basis, setBasis] = useState<365 | 360>(365)

  const result = useMemo(() => {
    if (!principal || !rate || !start || !end) return null
    return calcSimpleInterest({
      principal: Number(principal) || 0,
      annualRatePercent: Number(rate) || 0,
      startDate: start,
      endDate: end,
      yearBasis: basis,
    })
  }, [principal, rate, start, end, basis])

  return (
    <div className="tl-panel">
      <div className="tl-form">
        <div className="tl-grid2">
          <AmountInput id="it-principal" label="本金" value={principal} onChange={setPrincipal} placeholder="必填" />
          <div className="tl-field">
            <label className="tl-label" htmlFor="it-rate">
              约定年利率（%）
            </label>
            <input
              id="it-rate"
              className="tl-input"
              inputMode="decimal"
              value={rate}
              placeholder="例如 12"
              onChange={(e) => setRate(sanitizeAmountInput(e.target.value))}
            />
          </div>
        </div>
        <div className="tl-grid2">
          <div className="tl-field">
            <label className="tl-label" htmlFor="it-start">
              起算日
            </label>
            <input id="it-start" type="date" className="tl-input" value={start} onChange={(e) => setStart(e.target.value)} />
          </div>
          <div className="tl-field">
            <label className="tl-label" htmlFor="it-end">
              截止日
            </label>
            <input id="it-end" type="date" className="tl-input" value={end} onChange={(e) => setEnd(e.target.value)} />
          </div>
        </div>
        <div className="tl-field">
          <span className="tl-label">年基数</span>
          <div className="tl-chips">
            {([365, 360] as const).map((b) => (
              <button
                key={b}
                type="button"
                className={`tl-chip${basis === b ? ' is-active' : ''}`}
                onClick={() => setBasis(b)}
              >
                {b} 天
              </button>
            ))}
          </div>
        </div>
      </div>

      {result && !result.valid && <div className="tl-warn">{result.warning}</div>}
      {result?.valid && (
        <ResultCard total={result.interest} steps={result.steps}>
          <div className="tl-facts">
            <span>
              计息 <b>{result.days}</b> 天
            </span>
            <span>
              本息合计 <b>{result.total.toLocaleString('zh-CN')}</b> 元
            </span>
          </div>
        </ResultCard>
      )}
    </div>
  )
}

const PANELS: Record<ToolKey, () => React.JSX.Element> = {
  rmb: RmbTool,
  litigation: LitigationTool,
  severance: SeveranceTool,
  lawyerfee: LawyerFeeTool,
  offset: OffsetTool,
  delay: DelayTool,
  breach: BreachTool,
  interest: InterestTool,
}

export function ToolsPage() {
  const [tab, setTab] = useState(CATEGORIES[0].key)
  const [active, setActive] = useState<ToolKey | null>(null)
  const tool = active ? ALL_TOOLS.find((t) => t.key === active) ?? null : null
  const Panel = active ? PANELS[active] : null
  const list =
    tab === 'all' ? ALL_TOOLS : CATEGORIES.find((c) => c.key === tab)?.tools ?? []

  return (
    <div className="legal-page tl-page">
      <div className="legal-stage tl-stage">
        <header className="legal-head">
          <h1 className="legal-head__title">常用工具</h1>
        </header>

        {tool && Panel ? (
          <>
            <div className="tl-head">
              <button type="button" className="tl-back" onClick={() => setActive(null)}>
                <ArrowLeft size={14} />
                返回工具列表
              </button>
              <h2 className="tl-head__title">{tool.title}</h2>
            </div>
            <Panel />
          </>
        ) : (
          <>
            <div className="legal-seg legal-seg--tools" role="tablist" aria-label="工具分类">
              {CATEGORIES.map((c) => (
                <button
                  key={c.key}
                  type="button"
                  role="tab"
                  aria-selected={tab === c.key}
                  className={`legal-seg__item${tab === c.key ? ' is-active' : ''}`}
                  onClick={() => setTab(c.key)}
                >
                  {c.label}
                </button>
              ))}
            </div>

            <div className="tl-cards">
              {list.map((t) => {
                const Icon = t.icon
                return (
                  <button key={t.key} type="button" className="tl-card" onClick={() => setActive(t.key)}>
                    <span className={`tl-card__icon tone--${t.tone}`}>
                      <Icon size={18} strokeWidth={1.75} />
                    </span>
                    <span className="tl-card__title">{t.title}</span>
                    <span className="tl-card__desc">{t.desc}</span>
                  </button>
                )
              })}
            </div>
          </>
        )}
      </div>
    </div>
  )
}
