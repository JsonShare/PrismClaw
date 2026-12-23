/**
 * 复制富文本到剪贴板 —— 预览区 HTML 与纯文本双写，粘贴到公众号编辑器保留内联样式。
 *
 * 首选 Clipboard API（`text/html` + `text/plain`）；非安全上下文 / 权限拒绝时
 * 降级为离屏容器 + `Range` + `document.execCommand('copy')`。
 */

function toBlob(content: string, type: string): Blob {
  return new Blob([content], { type })
}

async function copyViaClipboardApi(html: string, plain: string): Promise<boolean> {
  if (typeof ClipboardItem === 'undefined' || !navigator.clipboard?.write) return false
  try {
    await navigator.clipboard.write([
      new ClipboardItem({
        'text/html': toBlob(html, 'text/html'),
        'text/plain': toBlob(plain, 'text/plain'),
      }),
    ])
    return true
  } catch {
    return false
  }
}

function copyViaExecCommand(html: string): boolean {
  const container = document.createElement('div')
  container.setAttribute('aria-hidden', 'true')
  container.style.position = 'fixed'
  container.style.left = '-9999px'
  container.style.top = '0'
  container.innerHTML = html
  document.body.appendChild(container)
  try {
    const range = document.createRange()
    range.selectNodeContents(container)
    const selection = window.getSelection()
    if (!selection) return false
    selection.removeAllRanges()
    selection.addRange(range)
    return document.execCommand('copy')
  } catch {
    return false
  } finally {
    window.getSelection()?.removeAllRanges()
    container.remove()
  }
}

/** 复制富文本；成功返回 true，失败返回 false（由调用方 toast 提示手动复制）。 */
export async function copyRich(html: string, plain: string): Promise<boolean> {
  if (await copyViaClipboardApi(html, plain)) return true
  return copyViaExecCommand(html)
}
