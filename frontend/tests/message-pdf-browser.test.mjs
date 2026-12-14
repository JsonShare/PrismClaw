import test, { after, before } from 'node:test'
import assert from 'node:assert/strict'
import fs from 'node:fs/promises'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'
import { chromium } from '@playwright/test'
import { getDocument, OPS, Util } from 'pdfjs-dist/legacy/build/pdf.mjs'

const frontendRoot = fileURLToPath(new URL('../', import.meta.url))
const repoRoot = path.resolve(frontendRoot, '..')
const outputDir = path.join(repoRoot, '.trae/specs/document-layout-closure/evidence/task11')
let vite
let browser
let page

before(async () => {
  await fs.mkdir(outputDir, { recursive: true })
  vite = await createServer({
    root: frontendRoot,
    configFile: path.join(frontendRoot, 'vite.config.ts'),
    logLevel: 'error',
    server: { host: '127.0.0.1', port: 5189, strictPort: false },
  })
  await vite.listen()
  const url = `http://127.0.0.1:${vite.httpServer.address().port}`
  browser = await chromium.launch({
    headless: true,
    ...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH
      ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH }
      : {}),
  })
  console.log('CHROMIUM_VERSION', browser.version())
  page = await browser.newPage({ viewport: { width: 1280, height: 1000 } })
  await page.route('**/src/main.tsx*', route => route.fulfill({
    contentType: 'text/javascript',
    body: "import '/src/index.css'; import '/src/theme/base.css'; import '/src/theme/light.css';",
  }))
  await page.addInitScript(() => {
    window.__printDocuments = []
    window.__printAfterDelay = 0
    const original = window.print
    window.print = function (...args) {
      if (window.frameElement?.getAttribute('aria-hidden') === 'true') {
        window.parent.__printDocuments.push('<!doctype html>' + document.documentElement.outerHTML)
        if (window.parent.__printAfterDelay !== null) {
          setTimeout(
            () => window.dispatchEvent(new Event('afterprint')),
            window.parent.__printAfterDelay || 0,
          )
        }
        return
      }
      return original.apply(this, args)
    }
  })
  await page.goto(url, { waitUntil: 'domcontentloaded' })
})

after(async () => {
  await browser?.close()
  await vite?.close()
})

function normalizeText(value) {
  return value.normalize('NFKC').replace(/\s+/g, '')
}

async function openExport(kind) {
  await page.evaluate(async kind => {
    const mod = await import('/tests/fixtures/messagePdfProbe.tsx')
    mod.unmountMessagePdfProbe()
    mod.mountMessagePdfProbe(kind)
    window.__printDocuments = []
  }, kind)
  const exportButton = page.getByRole('button', { name: '导出', exact: true }).first()
  await exportButton.waitFor()
  await exportButton.click()
}

async function capturePrintDocument(kind) {
  await openExport(kind)
  await page.getByRole('menuitem', { name: '打印 / 另存为 PDF' }).click()
  await page.waitForFunction(() => window.__printDocuments.length === 1, { timeout: 60_000 })
  const html = await page.evaluate(() => window.__printDocuments[0])
  assert.match(html, /^<!doctype html><html/i)
  return html
}

async function renderPdf(html, target) {
  const printPage = await browser.newPage()
  await printPage.setContent(html, { waitUntil: 'load' })
  await printPage.emulateMedia({ media: 'print' })
  assert.equal(await printPage.evaluate(() => document.compatMode), 'CSS1Compat')
  const layout = await printPage.evaluate(() => {
    const image = document.querySelector('.export-image img')
    const rect = image?.getBoundingClientRect()
    return {
      image: image ? {
        complete: image.complete,
        naturalWidth: image.naturalWidth,
        naturalHeight: image.naturalHeight,
        width: rect.width,
        height: rect.height,
        top: rect.top,
        bottom: rect.bottom,
        computedHeight: getComputedStyle(image).height,
      } : null,
      tableHeaders: document.querySelectorAll('thead').length,
    }
  })
  await printPage.pdf({ path: target, printBackground: true, preferCSSPageSize: true })
  await printPage.close()
  const stat = await fs.stat(target)
  assert.ok(stat.size > 1000)
  return layout
}

async function readPdf(pathname) {
  const data = new Uint8Array(await fs.readFile(pathname))
  const pdf = await getDocument({ data, useSystemFonts: true }).promise
  const pages = []
  for (let pageNumber = 1; pageNumber <= pdf.numPages; pageNumber++) {
    const pdfPage = await pdf.getPage(pageNumber)
    const viewport = pdfPage.getViewport({ scale: 1 })
    const textContent = await pdfPage.getTextContent()
    const items = []
    for (const item of textContent.items) {
      if (!('str' in item) || !item.str) continue
      const transform = Util.transform(viewport.transform, item.transform)
      const x = transform[4]
      const y = transform[5]
      const width = item.width
      const height = Math.hypot(transform[2], transform[3]) || item.height
      items.push({ str: item.str, x, y, width, height })
    }
    const operatorList = await pdfPage.getOperatorList()
    const images = []
    for (let index = 0; index < operatorList.fnArray.length; index++) {
      if (operatorList.fnArray[index] === OPS.paintImageXObject) {
        images.push(operatorList.argsArray[index])
      }
    }
    pages.push({
      number: pageNumber,
      width: viewport.width,
      height: viewport.height,
      items,
      text: normalizeText(items.map(item => item.str).join('')),
      images,
    })
  }
  const result = { numPages: pdf.numPages, pages }
  await pdf.destroy()
  return result
}

function assertTextInsidePage(pdf) {
  for (const page of pdf.pages) {
    for (const item of page.items) {
      assert.ok(item.x >= -1 && item.x + item.width <= page.width + 1,
        `page ${page.number}: horizontal overflow ${JSON.stringify(item)}`)
      assert.ok(item.y - item.height >= -1 && item.y <= page.height + 1,
        `page ${page.number}: vertical overflow ${JSON.stringify(item)}`)
    }
  }
}

function assertAllTokens(pdf, tokens) {
  const text = normalizeText(pdf.pages.map(page => page.text).join(''))
  const missing = tokens.filter(token => !text.includes(normalizeText(token)))
  assert.deepEqual(missing, [])
}

function assertMonotonicTokenRows(pdf, pattern, indexes) {
  const expected = new Set(indexes)
  const found = []
  for (const page of pdf.pages) {
    const lines = []
    for (const item of [...page.items].sort((a, b) => a.y - b.y || a.x - b.x)) {
      let line = lines.find(candidate => Math.abs(candidate.y - item.y) <= 2)
      if (!line) {
        line = { y: item.y, items: [] }
        lines.push(line)
      }
      line.items.push(item)
    }
    for (const line of lines) {
      const text = line.items.sort((a, b) => a.x - b.x).map(item => item.str).join('')
      for (const match of text.matchAll(new RegExp(pattern.source, pattern.flags.includes('g') ? pattern.flags : `${pattern.flags}g`))) {
        found.push({ index: Number(match[1]), page: page.number, y: line.y })
      }
    }
  }
  assert.equal(found.length, indexes.length)
  assert.deepEqual(found.map(item => item.index), indexes)
  assert.deepEqual([...new Set(found.map(item => item.index))].sort((a, b) => a - b), [...expected].sort((a, b) => a - b))
  for (const index of expected) {
    assert.ok(found.some(item => item.index === index), `missing row ${index}`)
  }
  for (const page of pdf.pages) {
    const rows = found.filter(item => item.page === page.number).sort((a, b) => a.y - b.y)
    for (let i = 1; i < rows.length; i++) {
      assert.ok(rows[i].y > rows[i - 1].y, `row order overlaps on page ${page.number}`)
      assert.ok(rows[i].y - rows[i - 1].y >= 8, `row pitch too small on page ${page.number}`)
    }
  }
}

const cases = [
  {
    kind: 'code',
    verify(pdf) {
      assert.ok(pdf.numPages >= 3)
      assertAllTokens(pdf, Array.from({ length: 180 }, (_, i) => `value_${String(i).padStart(3, '0')}`))
      assertAllTokens(pdf, Array.from({ length: 180 }, (_, i) => `=${i};`))
      assertMonotonicTokenRows(pdf, /value_(\d{3})/, Array.from({ length: 180 }, (_, i) => i))
    },
  },
  {
    kind: 'table',
    verify(pdf) {
      assert.ok(pdf.numPages >= 3)
      assertAllTokens(pdf, ['行号', '说明', '状态'])
      assertAllTokens(pdf, Array.from({ length: 90 }, (_, i) => `DETAIL_${String(i + 1).padStart(3, '0')}`))
      assertAllTokens(pdf, Array.from({ length: 90 }, (_, i) => `STATUS_${String(i + 1).padStart(3, '0')}`))
      assertMonotonicTokenRows(pdf, /ROW_(\d{3})/, Array.from({ length: 90 }, (_, i) => i + 1))
    },
  },
  {
    kind: 'image',
    verify(pdf, layout) {
      assert.equal(layout.image.complete, true)
      assert.deepEqual([layout.image.naturalWidth, layout.image.naturalHeight], [600, 2400])
      assert.ok(layout.image.width > 0 && layout.image.height > layout.image.width * 3.5)
      assert.ok(layout.image.height <= 926, `image exceeds 245mm: ${layout.image.height}`)
      assert.ok(layout.image.width <= 643, `image exceeds content width: ${layout.image.width}`)
      assertAllTokens(pdf, ['IMAGE_BEFORE_01', 'IMAGE_AFTER_01'])
      const painted = pdf.pages.flatMap(page => page.images)
      assert.ok(painted.some(image => image[1] === 600 && image[2] === 2400))
      assert.equal(pdf.numPages, 2)
    },
  },
  {
    kind: 'normal',
    verify(pdf) {
      assert.equal(pdf.numPages, 1)
      assertAllTokens(pdf, ['这是一段普通回答，用于确认导出基线。'])
    },
  },
  {
    kind: 'long',
    verify(pdf) {
      assert.ok(pdf.numPages >= 3)
      assertAllTokens(pdf, Array.from({ length: 120 }, (_, i) => `LONG_PARAGRAPH_${String(i + 1).padStart(3, '0')}`))
      assertAllTokens(pdf, Array.from({ length: 120 }, (_, i) => `END_${String(i + 1).padStart(3, '0')}`))
    },
  },
  {
    kind: 'mixed',
    verify(pdf) {
      assertAllTokens(pdf, [
        'MIXED_HEADING_01', 'MIXED_PLAIN_BEFORE', 'MIXED_BOLD_01', 'MIXED_CODE_01',
        'MIXED_LIST_01', 'MIXED_LIST_02', 'MIXED_QUOTE_01', 'MIXED_BLOCK_CODE',
        'MIXED_COL_A', 'MIXED_COL_B', 'MIXED_CELL_A', 'MIXED_CELL_B', 'MIXED_AFTER_01',
      ])
    },
  },
]

for (const { kind, verify } of cases) {
  test(`${kind}：真实消息菜单打印保留完整内容且无文本越界`, { timeout: 180_000 }, async () => {
    const html = await capturePrintDocument(kind)
    assert.doesNotMatch(html, /<img[^>]+style=/i)
    const target = path.join(outputDir, `${kind}.pdf`)
    const layout = await renderPdf(html, target)
    const pdf = await readPdf(target)
    assertTextInsidePage(pdf)
    verify(pdf, layout)
    await fs.writeFile(path.join(outputDir, `${kind}-print.html`), html, 'utf8')
    console.log('PRINT_PDF_VERIFIED', kind, pdf.numPages, pdf.pages.map(page => page.items.length).join(','))
  })
}

test('自动导出失败警告随交付物显示且不暴露内部异常', { timeout: 60_000 }, async () => {
  await openExport('export-warning')
  const warning = page.getByRole('status').filter({ hasText: 'PDF 自动导出失败' })
  await warning.waitFor()
  const text = await warning.textContent()
  assert.match(text, /原始文稿已保留/)
  assert.match(text, /Word 中另存为 PDF/)
  const bubbleText = await page.locator('body').textContent()
  assert.match(bubbleText, /报告\.pdoc/)
  assert.doesNotMatch(text, /Traceback|\/Users\/|OfficeCLI|ConvertError/)
})

test('Word 下载保留图片且无打印专用尺寸，重入与卸载不遗留 iframe', { timeout: 180_000 }, async () => {
  await openExport('image')
  const downloadPromise = page.waitForEvent('download')
  await page.getByRole('menuitem', { name: '下载为 Word' }).click()
  const download = await downloadPromise
  const wordPath = path.join(outputDir, 'image-word.doc')
  await download.saveAs(wordPath)
  const wordHtml = await fs.readFile(wordPath, 'utf8')
  assert.match(wordHtml, /WordDocument/)
  assert.match(wordHtml, /<img[^>]+src="data:image\/png;base64,/i)
  assert.doesNotMatch(wordHtml, /<img[^>]+style=/i)
  assert.match(wordHtml, /IMAGE_BEFORE_01/)
  assert.match(wordHtml, /IMAGE_AFTER_01/)

  await page.evaluate(() => { window.__printDocuments = []; window.__printAfterDelay = 1000 })
  await page.getByRole('button', { name: '导出', exact: true }).first().click()
  await page.evaluate(() => {
    const item = Array.from(document.querySelectorAll('[role="menuitem"]'))
      .find(element => element.textContent?.includes('打印 / 另存为 PDF'))
    if (!item) throw new Error('print menu item missing')
    item.click()
    item.click()
  })
  await page.waitForFunction(() => window.__printDocuments.length === 1, { timeout: 60_000 })
  await page.waitForTimeout(250)
  const iframeCount = await page.locator('iframe[aria-hidden="true"]').count()
  assert.equal(iframeCount, 1)
  await page.waitForTimeout(1200)
  assert.equal(await page.locator('iframe[aria-hidden="true"]').count(), 0)

  await page.evaluate(() => { window.__printDocuments = []; window.__printAfterDelay = 10_000 })
  await page.getByRole('button', { name: '导出', exact: true }).first().click()
  await page.getByRole('menuitem', { name: '打印 / 另存为 PDF' }).click()
  await page.waitForFunction(() => window.__printDocuments.length === 1, { timeout: 60_000 })
  await page.evaluate(async () => {
    const mod = await import('/tests/fixtures/messagePdfProbe.tsx')
    mod.unmountMessagePdfProbe()
  })
  assert.equal(await page.locator('iframe[aria-hidden="true"]').count(), 0)
  await page.evaluate(() => { window.__printAfterDelay = 0 })

  await openExport('text')
  await page.evaluate(() => {
    window.__printAfterDelay = null
    const originalSetTimeout = window.setTimeout.bind(window)
    window.setTimeout = (handler, delay, ...args) => {
      if (delay === 30 * 60 * 1000) {
        window.__pendingPrintCleanup = () => handler(...args)
        return -1
      }
      return originalSetTimeout(handler, delay, ...args)
    }
  })
  await page.getByRole('menuitem', { name: '打印 / 另存为 PDF' }).click()
  await page.waitForFunction(() => window.__printDocuments.length === 1, { timeout: 60_000 })
  assert.equal(await page.locator('iframe[aria-hidden="true"]').count(), 1)
  await page.evaluate(() => window.__pendingPrintCleanup())
  assert.equal(await page.locator('iframe[aria-hidden="true"]').count(), 0)
  await page.evaluate(() => { window.__printAfterDelay = 0 })
})
