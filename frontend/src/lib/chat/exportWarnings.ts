import type { ExportWarning, MessageMetadata } from '../../types'

export function outputFilesMetadataPatch(
  data: unknown,
): Pick<MessageMetadata, 'outputFiles' | 'exportWarnings'> | null {
  if (!data || typeof data !== 'object') return null
  const record = data as Record<string, unknown>
  const hasFiles = Object.hasOwn(record, 'files')
  const hasWarnings = Object.hasOwn(record, 'export_warnings')
  if (!hasFiles && !hasWarnings) return null
  const files = Array.isArray(record.files)
    ? record.files.filter((path): path is string =>
      typeof path === 'string' && path.trim().length > 0)
    : []
  return {
    ...(hasFiles ? { outputFiles: files } : {}),
    ...(hasWarnings ? { exportWarnings: normalizeExportWarnings(record.export_warnings) } : {}),
  }
}

export function normalizeExportWarnings(value: unknown): ExportWarning[] {
  if (!Array.isArray(value)) return []
  return value.flatMap((warning): ExportWarning[] => {
    if (!warning || typeof warning !== 'object' || Array.isArray(warning)) return []
    const code = Reflect.get(warning, 'code')
    const format = Reflect.get(warning, 'format')
    if (code === 'docx_style_failed' && format === 'docx') {
      return [{ code, format: 'docx' }]
    }
    if (code !== 'auto_export_failed') return []
    if (format !== 'docx' && format !== 'pdf') return []
    return [{ code, format }]
  })
}

export function exportWarningText(warning: ExportWarning): string {
  if (warning.code === 'docx_style_failed') {
    return 'Word 内容已保留，但自动排版未完成；可下载后手动调整字体、间距和表格样式。'
  }
  const pdfStep = warning.format === 'pdf' ? '如需 PDF，请在 Word 中另存为 PDF。' : ''
  return `${warning.format.toUpperCase()} 自动导出失败；原始文稿已保留，可在右侧文稿面板手动导出 Word。${pdfStep}`
}
