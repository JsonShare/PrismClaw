/**
 * 交付方式口径（medical 病历整理 / medical 翻译共用）。
 *
 * 默认**不产出文件**：用户只是提问或粘贴文本时，直接回复正文即可，
 * 为一段话生成 Word 属于多余动作。只有两种情况才交付文件：
 * 1. 用户上传了材料（原件需要成文改写）；
 * 2. 用户在补充信息里明确要求文件或指定格式。
 *
 * 注意：不要写「没有交付文件的回复视为未完成」这类强制语——它会让技能
 * 对任何输入都去生成文件，正是这条口径要避免的行为。
 */
export function deliveryLine(options: { uploaded: boolean; fileSpec: string }): string {
  return options.uploaded
    ? `交付方式：随附${options.fileSpec}；正文简要说明要点与待确认项。`
    : '交付方式：直接在回复中给出结果，默认不生成文件；只有我明确要求文件或指定格式时才产出文件。'
}
