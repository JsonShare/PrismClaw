import test, { after, before } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'
import { chromium } from '@playwright/test'

const frontendRoot = fileURLToPath(new URL('../', import.meta.url))
const repoRoot = path.resolve(frontendRoot, '..')
const evidenceDir = path.join(repoRoot, '.trae/specs/document-layout-audit/evidence/remediation-a-b')
const label = process.env.PRISMDOC_PROBE_LABEL || 'after'
const fixturePath = '/tests/fixtures/prismdocScreenProbe.tsx'

let vite
let browser
let page
let baseURL
const browserErrors = []

before(async () => {
  vite = await createServer({
    root: frontendRoot,
    configFile: path.join(frontendRoot, 'vite.config.ts'),
    logLevel: 'error',
    server: { host: '127.0.0.1', port: 5187, strictPort: false },
  })
  await vite.listen()
  baseURL = `http://127.0.0.1:${vite.httpServer.address().port}`
  browser = await chromium.launch({
    headless: true,
    ...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH
      ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH }
      : {}),
  })
  page = await browser.newPage({ viewport: { width: 1440, height: 1100 }, deviceScaleFactor: 1 })
  page.on('pageerror', error => browserErrors.push(error.message))
  page.on('console', message => { if (message.type() === 'error') browserErrors.push(message.text()) })

  // 不启动完整 App / 不请求后端；仍加载生产入口使用的同一套全局主题 CSS。
  await page.route('**/src/main.tsx*', route => route.fulfill({
    contentType: 'text/javascript',
    body: [
      "import '/src/index.css'",
      "import '/src/theme/base.css'",
      "import '/src/theme/dark.css'",
      "import '/src/theme/light.css'",
    ].join('\n'),
  }))
  await page.goto(baseURL, { waitUntil: 'domcontentloaded' })
  await page.evaluate(async fixture => {
    const mod = await import(fixture)
    mod.mountPrismDocScreenProbe()
  }, fixturePath)
  await page.waitForSelector('.ProseMirror.prismdoc-editor ol > li[data-cn-number]')
  await page.waitForFunction(() => document.querySelectorAll('.prismdoc-editor h6').length === 1)
})

after(async () => {
  await browser?.close()
  await vite?.close()
})

async function snapshot(theme) {
  return page.locator('.prismdoc-editor').evaluate((editor, nextTheme) => {
    document.documentElement.dataset.theme = nextTheme
    const cs = element => {
      const style = getComputedStyle(element)
      return {
        color: style.color,
        backgroundColor: style.backgroundColor,
        borderTopColor: style.borderTopColor,
        fontSize: style.fontSize,
        fontFamily: style.fontFamily,
        fontWeight: style.fontWeight,
        lineHeight: style.lineHeight,
        textAlign: style.textAlign,
        textIndent: style.textIndent,
        display: style.display,
        breakAfter: style.breakAfter,
        paddingLeft: style.paddingLeft,
      }
    }
    const rect = element => {
      const r = element.getBoundingClientRect()
      return { top: r.top, bottom: r.bottom, left: r.left, right: r.right, width: r.width, height: r.height }
    }
    const pick = selector => {
      const element = editor.querySelector(selector)
      return element ? { ...cs(element), rect: rect(element), text: element.textContent } : null
    }
    const firstTextRect = paragraph => {
      if (!paragraph) return null
      const range = document.createRange()
      range.selectNodeContents(paragraph)
      return Array.from(range.getClientRects()).find(r => r.width > 0) || null
    }
    const lists = Array.from(editor.querySelectorAll('ol')).map((ol, order) => ({
      order,
      start: ol.getAttribute('start'),
      listStyleType: getComputedStyle(ol).listStyleType,
      items: Array.from(ol.children).filter(li => li.tagName === 'LI').map(li => {
        const paragraphs = Array.from(li.children).filter(el => el.tagName === 'P')
        const first = paragraphs[0]
        const continuation = paragraphs[1]
        const marker = getComputedStyle(li, '::before')
        const textRect = firstTextRect(first)
        return {
          text: first?.textContent || '',
          cnNumber: li.getAttribute('data-cn-number'),
          markerContent: marker.content,
          markerDisplay: marker.display,
          markerColor: marker.color,
          listStyleType: getComputedStyle(li).listStyleType,
          li: { ...cs(li), rect: rect(li) },
          first: first ? { ...cs(first), rect: rect(first), textRect: textRect && { left: textRect.left, top: textRect.top, bottom: textRect.bottom } } : null,
          continuation: continuation ? { ...cs(continuation), rect: rect(continuation) } : null,
        }
      }),
      rect: rect(ol),
    }))
    return {
      theme: nextTheme,
      editor: cs(editor),
      h2: pick(':scope > h2'), h3: pick(':scope > h3'),
      h4: pick(':scope > h4'), h5: pick(':scope > h5'), h6: pick(':scope > h6'),
      body: pick(':scope > p'),
      table: pick('table'), th: pick('th'), td: pick('td'), cellParagraph: pick('td > p'),
      pre: pick('pre'), preCode: pick('pre code'), inlineCode: pick(':scope > p code'),
      link: pick(':scope > p a'), blockquote: pick('blockquote'), quoteParagraph: pick('blockquote p'),
      lists,
      domNumbers: Array.from(editor.querySelectorAll('ol > li')).map(li => li.getAttribute('data-cn-number')),
      horizontalOverflow: editor.scrollWidth > editor.clientWidth + 1,
      scrollWidth: editor.scrollWidth,
      clientWidth: editor.clientWidth,
    }
  }, theme)
}

// 在已切换到目标主题后，沿祖先链合成实际背景并计算对比度。
async function contrastSnapshot(theme) {
  return page.locator('.prismdoc-editor').evaluate((editor, nextTheme) => {
    document.documentElement.dataset.theme = nextTheme
    const parse = value => {
      const match = value.match(/rgba?\(([^)]+)\)/)
      if (!match) return null
      const parts = match[1].split(/[\s,\/]+/).filter(Boolean).map(Number)
      return { r: parts[0], g: parts[1], b: parts[2], a: parts.length > 3 ? parts[3] : 1 }
    }
    const blend = (foreground, background) => {
      const a = foreground.a
      return {
        r: foreground.r * a + background.r * (1 - a),
        g: foreground.g * a + background.g * (1 - a),
        b: foreground.b * a + background.b * (1 - a),
        a: 1,
      }
    }
    const background = element => {
      const layers = []
      for (let node = element; node && node.nodeType === 1; node = node.parentElement) {
        const color = parse(getComputedStyle(node).backgroundColor)
        if (color?.a) layers.push(color)
      }
      let result = { r: 13, g: 17, b: 23, a: 1 }
      for (const layer of layers.reverse()) result = blend(layer, result)
      return result
    }
    const luminance = ({ r, g, b }) => {
      const channel = value => {
        value /= 255
        return value <= .04045 ? value / 12.92 : ((value + .055) / 1.055) ** 2.4
      }
      return .2126 * channel(r) + .7152 * channel(g) + .0722 * channel(b)
    }
    const measure = (element, foregroundColor = getComputedStyle(element).color) => {
      const bg = background(element)
      const foreground = blend(parse(foregroundColor), bg)
      const l1 = luminance(foreground)
      const l2 = luminance(bg)
      return {
        ratio: (Math.max(l1, l2) + .05) / (Math.min(l1, l2) + .05),
        color: foregroundColor,
        background: bg,
      }
    }
    const targets = {
      body: ':scope > p', h1: ':scope > h1', h2: ':scope > h2', h3: ':scope > h3',
      h4: ':scope > h4', h5: ':scope > h5', h6: ':scope > h6', th: 'th', td: 'td',
      preCode: 'pre code', inlineCode: ':scope > p code', link: ':scope > p a',
      blockquote: 'blockquote p',
    }
    const result = Object.fromEntries(Object.entries(targets).map(([name, selector]) => {
      const element = editor.querySelector(selector)
      return [name, measure(element)]
    }))
    const firstOrderedItem = editor.querySelector('ol > li')
    result.orderedMarker = measure(firstOrderedItem, getComputedStyle(firstOrderedItem, '::before').color)
    const borderColor = getComputedStyle(editor.querySelector('th')).borderTopColor
    result.tableBorderHeader = measure(editor.querySelector('th'), borderColor)
    result.tableBorderAlt = measure(editor.querySelector('tbody tr:first-child td'), borderColor)
    result.tableBorderRow = measure(editor.querySelector('tbody tr:nth-child(2) td') || editor.querySelector('tbody tr:last-child td'), borderColor)
    return result
  }, theme)
}

function evaluateReport(light, dark, contrast, interaction) {
  const failures = []
  const check = (condition, id, details = {}) => {
    if (!condition) failures.push({ id, ...details })
  }
  const px = value => Number.parseFloat(value)

  for (const [name, report] of [['light', light], ['dark', dark]]) {
    for (const [id, actual] of [
      ['table', report.table.fontSize], ['th', report.th.fontSize], ['td', report.td.fontSize],
      ['pre', report.pre.fontSize], ['preCode', report.preCode.fontSize],
    ]) check(Math.abs(px(actual) - 14) < .05, `${name}-${id}-font-14px`, { actual })
    check(report.th.fontWeight === '600', `${name}-th-weight-preserved`, { actual: report.th.fontWeight })
    check(!report.horizontalOverflow, `${name}-no-horizontal-overflow`, {
      scrollWidth: report.scrollWidth, clientWidth: report.clientWidth,
    })
  }

  for (const level of ['h4', 'h5', 'h6']) {
    for (const property of ['fontSize', 'fontFamily', 'fontWeight', 'textAlign', 'textIndent', 'breakAfter']) {
      check(light[level][property] === light.h3[property], `${level}-${property}-matches-h3`, {
        expected: light.h3[property], actual: light[level][property],
      })
    }
  }

  // 每个 ol 的直接 li 按列表分组；顶层第二项排在嵌套列表之前是 DOM 顺序。
  const expectedByList = [['四', '五'], ['七'], ['九十九']]
  assert.equal(light.lists.length, expectedByList.length, 'fixture 应包含三层 ol')
  light.lists.forEach((list, listIndex) => {
    const expectedNumbers = expectedByList[listIndex]
    const actualNumbers = list.items.map(item => item.cnNumber)
    check(JSON.stringify(actualNumbers) === JSON.stringify(expectedNumbers), `list-${list.order}-cn-numbers`, {
      expected: expectedNumbers, actual: actualNumbers,
    })
    check(list.start === ['4', '7', '99'][listIndex], `list-${list.order}-start-preserved`, { actual: list.start })
    check(list.listStyleType === 'none', `list-${list.order}-native-marker-reset`, { actual: list.listStyleType })
    for (const item of list.items) {
      check(item.markerContent === `"${item.cnNumber}、"`, `list-${list.order}-${item.cnNumber}-marker-visible`, {
        actual: item.markerContent,
      })
      check(item.first.display === 'block', `list-${list.order}-first-block`, { actual: item.first.display })
      if (item.continuation) {
        check(item.continuation.display === 'block', `list-${list.order}-continuation-block`, {
          actual: item.continuation.display,
        })
        check(item.continuation.rect.top >= item.first.rect.bottom - 1, `list-${list.order}-continuation-new-line`, {
          firstBottom: item.first.rect.bottom, continuationTop: item.continuation.rect.top,
        })
        check(Math.abs(item.continuation.rect.left - item.first.rect.left) <= 1.5, `list-${list.order}-continuation-left-aligned`, {
          firstLeft: item.first.rect.left, continuationLeft: item.continuation.rect.left,
        })
      }
    }
  })
  const top = light.lists[0]?.items[0]
  const nested = light.lists[1]?.items[0]
  const deepest = light.lists[2]?.items[0]
  check(nested && top && nested.li.rect.left > top.li.rect.left + 10, 'nested-level-1-indented', {
    top: top?.li.rect.left, nested: nested?.li.rect.left,
  })
  check(deepest && nested && deepest.li.rect.left > nested.li.rect.left + 10, 'nested-level-2-indented', {
    nested: nested?.li.rect.left, deepest: deepest?.li.rect.left,
  })
  const deepestMarkerColumn = deepest ? deepest.first.rect.left - deepest.li.rect.left : 0
  check(deepestMarkerColumn >= 3.5 * Number.parseFloat(light.h3.fontSize), 'long-cn-number-has-marker-column', {
    deepestMarkerColumn, minimum: 3.5 * Number.parseFloat(light.h3.fontSize), marker: deepest?.markerContent,
  })

  for (const [name, measurement] of Object.entries(contrast)) {
    const minimum = name.startsWith('tableBorder') ? 3 : 4.5
    check(measurement.ratio >= minimum, `dark-contrast-${name}`, { ...measurement, minimum })
  }
  check(dark.editor.color !== light.editor.color, 'dark-ink-overridden', {
    light: light.editor.color, dark: dark.editor.color,
  })
  check(dark.th.backgroundColor !== light.th.backgroundColor, 'dark-table-header-fill', {
    light: light.th.backgroundColor, dark: dark.th.backgroundColor,
  })
  check(dark.pre.backgroundColor !== light.pre.backgroundColor, 'dark-code-fill', {
    light: light.pre.backgroundColor, dark: dark.pre.backgroundColor,
  })

  const allNumbers = light.domNumbers
  check(JSON.stringify(interaction.afterTypeNumbers) === JSON.stringify(allNumbers), 'numbers-survive-typing', {
    expected: allNumbers, actual: interaction.afterTypeNumbers,
  })
  check(interaction.afterTypeStarts === '4,7,99', 'dom-starts-survive-typing', { actual: interaction.afterTypeStarts })
  check(interaction.typedJSON.present, 'typing-produces-json-update')
  check(JSON.stringify(interaction.typedJSON.starts) === '[4,7,99]', 'json-starts-survive-typing', {
    actual: interaction.typedJSON.starts,
  })
  check(interaction.undoWorked && !interaction.afterUndoHasAddedText, 'undo-restores-text', {
    undoWorked: interaction.undoWorked, afterUndoText: interaction.afterUndoText,
  })
  check(JSON.stringify(interaction.afterUndoNumbers) === JSON.stringify(allNumbers), 'numbers-survive-undo', {
    expected: allNumbers, actual: interaction.afterUndoNumbers,
  })
  check(browserErrors.length === 0, 'browser-errors', { errors: browserErrors })
  return failures
}

test('真实 Tiptap：D-01/D-02/D-06 计算样式、几何与编辑往返', { timeout: 120_000 }, async () => {
  await fs.mkdir(evidenceDir, { recursive: true })
  const light = await snapshot('light')
  await page.screenshot({ path: path.join(evidenceDir, `${label}-screen-light.png`), fullPage: true })
  const dark = await snapshot('dark')
  const contrast = await contrastSnapshot('dark')
  await page.screenshot({ path: path.join(evidenceDir, `${label}-screen-dark.png`), fullPage: true })

  await snapshot('light')
  const firstParagraph = page.locator('.prismdoc-editor > ol > li:first-child > p:first-child')
  await firstParagraph.click()
  await page.keyboard.press('End')
  await page.keyboard.type('【交互新增】')
  await page.waitForFunction(() => document.querySelector('.prismdoc-editor')?.textContent.includes('【交互新增】'))
  const readInteraction = () => page.locator('.prismdoc-editor').evaluate(editor => ({
    text: editor.textContent,
    numbers: Array.from(editor.querySelectorAll('ol > li')).map(li => li.getAttribute('data-cn-number')),
    starts: Array.from(editor.querySelectorAll('ol')).map(ol => ol.getAttribute('start')).join(','),
  }))
  const afterType = await readInteraction()
  const typedJSON = await page.evaluate(async () => {
    const mod = await import('/tests/fixtures/prismdocScreenProbe.tsx')
    const json = mod.getProbeState().json
    const starts = []
    const walk = node => {
      if (!node || typeof node !== 'object') return
      if (node.type === 'orderedList') starts.push(node.attrs?.start)
      if (Array.isArray(node.content)) node.content.forEach(walk)
    }
    walk(json)
    return { present: Boolean(json), starts }
  })
  const undoWorked = await page.evaluate(async () => {
    const mod = await import('/tests/fixtures/prismdocScreenProbe.tsx')
    return mod.undoProbe()
  })
  await page.waitForTimeout(100)
  const afterUndo = await readInteraction()
  const interaction = {
    typedJSON,
    undoWorked,
    afterTypeNumbers: afterType.numbers,
    afterTypeStarts: afterType.starts,
    afterUndoNumbers: afterUndo.numbers,
    afterUndoHasAddedText: afterUndo.text.includes('【交互新增】'),
    afterUndoText: afterUndo.text,
  }

  const tableJSON = await page.evaluate(async () => {
    const mod = await import('/tests/fixtures/prismdocScreenProbe.tsx')
    return mod.getTableJSON()
  })
  const firstRow = tableJSON?.content?.[0]?.content?.[0]?.attrs
  const secondRow = tableJSON?.content?.[1]?.content?.[0]?.attrs
  assert.equal(firstRow?.colspan, 2, 'colspan must survive ProseMirror JSON roundtrip')
  assert.deepEqual(firstRow?.colwidth, [300, 180], 'colwidth must survive JSON roundtrip')
  assert.equal(secondRow?.rowspan, 2, 'rowspan must survive JSON roundtrip')

  const failures = evaluateReport(light, dark, contrast, interaction)
  const report = {
    label,
    tableJSON,
    url: baseURL,
    browser: browser.version(),
    errors: browserErrors,
    contrast,
    light,
    dark,
    interaction,
    failures,
  }
  const reportPath = path.join(evidenceDir, `${label}-screen-computed.json`)
  await fs.writeFile(reportPath, JSON.stringify(report, null, 2))
  assert.deepEqual(failures, [], `PrismDoc 屏幕契约失败，证据：${reportPath}`)
})
