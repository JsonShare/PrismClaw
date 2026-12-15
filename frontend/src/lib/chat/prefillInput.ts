import { encodeChip, splitMarkers } from './inputMarkers'

interface PrefillClearInput {
  fromPrefill: boolean
  currentInput: string
  submittedInput: string
}

function visibleTextWithoutSkillMarkers(value: string): string {
  return splitMarkers(value)
    .map((segment) => {
      if (segment.type === 'text') return segment.text
      return segment.chip.kind === 'skill' ? '' : encodeChip(segment.chip)
    })
    .join('')
    .replace(/\r\n?/g, '\n')
    .replace(/[ \t]+\n/g, '\n')
    .trim()
}

/**
 * 自动预填发送后，技能选中态会被消费，ChatInputBox 随之移除技能卡片并回写
 * 不带 marker 的正文。这种变化不能被误判为“用户改写了草稿”而拒绝清空。
 */
export function shouldClearPrefillInput({
  fromPrefill,
  currentInput,
  submittedInput,
}: PrefillClearInput): boolean {
  if (!fromPrefill) return true
  if (currentInput === submittedInput) return true
  return visibleTextWithoutSkillMarkers(currentInput)
    === visibleTextWithoutSkillMarkers(submittedInput)
}
