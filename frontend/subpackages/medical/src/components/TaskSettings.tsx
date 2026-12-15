import { useId, type ReactNode } from 'react'
import { RotateCcw, SlidersHorizontal } from 'lucide-react'
import {
  LANGUAGE_OPTIONS,
  RECORD_FOCUS_OPTIONS,
  TRANSLATION_SCENES,
  type InputKind,
  type RecordSettings,
  type TranslationSettings,
} from '../lib/taskTemplates'

interface FrameProps {
  summary: string
  preview: string
  disabled?: boolean
  onReset: () => void
  children: ReactNode
}

function TaskSettingsFrame({ summary, preview, disabled = false, onReset, children }: FrameProps) {
  return (
    <details className="med-task-settings">
      <summary className="med-task-settings__summary">
        <SlidersHorizontal size={15} aria-hidden="true" />
        <span>任务设置</span>
        <span className="med-task-settings__current">{summary}</span>
      </summary>
      <div className="med-task-settings__panel">
        <fieldset className="med-task-settings__fields" disabled={disabled}>
          <div className="med-task-settings__grid">{children}</div>
          <div className="med-task-settings__actions">
            <button type="button" className="med-task-settings__reset" onClick={onReset}>
              <RotateCcw size={13} aria-hidden="true" />
              恢复默认
            </button>
          </div>
        </fieldset>
        <details className="med-task-preview">
          <summary>预览提交说明</summary>
          <pre>{preview}</pre>
        </details>
      </div>
    </details>
  )
}

interface FieldProps {
  label: string
  children: ReactNode
  wide?: boolean
  group?: boolean
}

function Field({ label, children, wide = false, group = false }: FieldProps) {
  const className = `med-task-field${wide ? ' med-task-field--wide' : ''}`
  if (group) {
    return (
      <fieldset className={className}>
        <legend>{label}</legend>
        {children}
      </fieldset>
    )
  }
  return (
    <label className={className}>
      <span>{label}</span>
      {children}
    </label>
  )
}

interface RecordPanelProps {
  settings: RecordSettings
  kind: InputKind
  summary: string
  preview: string
  disabled?: boolean
  onChange: (value: RecordSettings) => void
  onReset: () => void
}

export function RecordTaskSettings({
  settings, kind, summary, preview, disabled, onChange, onReset,
}: RecordPanelProps) {
  return (
    <TaskSettingsFrame summary={summary} preview={preview} disabled={disabled} onReset={onReset}>
      <Field label="交付形式">
        <select
          value={settings.delivery}
          onChange={(event) => onChange({
            ...settings,
            delivery: event.target.value as RecordSettings['delivery'],
          })}
        >
          <option value="auto">自动（{kind === 'file' ? 'HTML 病历页' : '可核对文字稿'}）</option>
          <option value="html">全景病历 HTML</option>
          <option value="text">可核对文字稿</option>
          <option value="mdt">MDT 摘要</option>
        </select>
      </Field>
      <Field label="患者称呼">
        <input
          value={settings.patient}
          maxLength={50}
          placeholder="默认使用资料中的身份"
          onChange={(event) => onChange({ ...settings, patient: event.target.value })}
        />
      </Field>
      <Field label="资料范围">
        <input
          value={settings.scope}
          maxLength={200}
          placeholder={kind === 'file' ? '默认全部文件，可指定页码' : '默认全部记录'}
          onChange={(event) => onChange({ ...settings, scope: event.target.value })}
        />
      </Field>
      <Field label="时间范围">
        <input
          value={settings.timeRange}
          maxLength={100}
          placeholder="默认全部就诊记录"
          onChange={(event) => onChange({ ...settings, timeRange: event.target.value })}
        />
      </Field>
      <Field label="整理重点" wide group>
        <span className="med-task-checks">
          {RECORD_FOCUS_OPTIONS.map((option) => (
            <label key={option.value}>
              <input
                type="checkbox"
                checked={settings.focus.includes(option.value)}
                onChange={(event) => {
                  if (!event.target.checked && settings.focus.length === 1) return
                  const focus = event.target.checked
                    ? [...new Set([...settings.focus, option.value])]
                    : settings.focus.filter((item) => item !== option.value)
                  onChange({ ...settings, focus })
                }}
              />
              {option.label}
            </label>
          ))}
        </span>
      </Field>
      <Field label="特殊要求" wide>
        <textarea
          rows={2}
          maxLength={500}
          value={settings.special}
          placeholder="没有可留空；不要在此填写患者隐私补充信息"
          onChange={(event) => onChange({ ...settings, special: event.target.value })}
        />
      </Field>
    </TaskSettingsFrame>
  )
}

interface TranslationPanelProps {
  settings: TranslationSettings
  summary: string
  preview: string
  disabled?: boolean
  onChange: (value: TranslationSettings) => void
  onReset: () => void
}

function LanguageInput({
  label, value, includeAuto, onChange,
}: {
  label: string
  value: string
  includeAuto: boolean
  onChange: (value: string) => void
}) {
  const listId = useId()
  const options = includeAuto
    ? LANGUAGE_OPTIONS
    : LANGUAGE_OPTIONS.filter((option) => option.value !== 'auto')
  return (
    <Field label={label}>
      {includeAuto ? (
        <select value={value} onChange={(event) => onChange(event.target.value)}>
          {options.map((option) => (
            <option key={option.value} value={option.value}>{option.label}</option>
          ))}
        </select>
      ) : (
        <>
          <input
            list={listId}
            value={value}
            maxLength={40}
            onChange={(event) => onChange(event.target.value)}
          />
          <datalist id={listId}>
            {options.map((option) => (
              <option key={option.value} value={option.value}>{option.label}</option>
            ))}
          </datalist>
        </>
      )}
    </Field>
  )
}

export function TranslationTaskSettings({
  settings, summary, preview, disabled, onChange, onReset,
}: TranslationPanelProps) {
  return (
    <TaskSettingsFrame summary={summary} preview={preview} disabled={disabled} onReset={onReset}>
      <LanguageInput
        label="源语言"
        value={settings.sourceLang}
        includeAuto
        onChange={(sourceLang) => onChange({ ...settings, sourceLang })}
      />
      <LanguageInput
        label="目标语言"
        value={settings.targetLang}
        includeAuto={false}
        onChange={(targetLang) => onChange({ ...settings, targetLang })}
      />
      <Field label="内容场景">
        <select
          value={settings.scene}
          onChange={(event) => onChange({ ...settings, scene: event.target.value })}
        >
          {TRANSLATION_SCENES.map((option) => (
            <option key={option.value} value={option.value}>{option.label}</option>
          ))}
        </select>
      </Field>
      <Field label="交付形式">
        <select
          value={settings.delivery}
          onChange={(event) => onChange({
            ...settings,
            delivery: event.target.value as TranslationSettings['delivery'],
          })}
        >
          <option value="bilingual">双语对照</option>
          <option value="translation">仅译文</option>
          <option value="glossary">译文加术语表</option>
        </select>
      </Field>
      <Field label="翻译范围">
        <input
          value={settings.scope}
          maxLength={200}
          placeholder="默认全部，可指定章节或页码"
          onChange={(event) => onChange({ ...settings, scope: event.target.value })}
        />
      </Field>
      <Field label="专业方向">
        <input
          value={settings.specialty}
          maxLength={100}
          placeholder="默认自动判断"
          onChange={(event) => onChange({ ...settings, specialty: event.target.value })}
        />
      </Field>
      <Field label="特殊要求" wide>
        <textarea
          rows={2}
          maxLength={500}
          value={settings.special}
          placeholder="没有可留空"
          onChange={(event) => onChange({ ...settings, special: event.target.value })}
        />
      </Field>
    </TaskSettingsFrame>
  )
}
