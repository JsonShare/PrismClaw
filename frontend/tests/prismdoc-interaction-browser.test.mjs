import test, { after, before } from 'node:test'
import assert from 'node:assert/strict'
import path from 'node:path'
import { fileURLToPath } from 'node:url'
import { createServer } from 'vite'
import { chromium } from '@playwright/test'

const frontendRoot = fileURLToPath(new URL('../', import.meta.url))
const fixturePath = '/tests/fixtures/prismdocInteractionProbe.tsx'
let vite
let browser
let page
const errors = []

before(async () => {
  vite = await createServer({
    root: frontendRoot,
    configFile: path.join(frontendRoot, 'vite.config.ts'),
    logLevel: 'error',
    server: { host: '127.0.0.1', port: 5188, strictPort: false },
  })
  await vite.listen()
  const url = `http://127.0.0.1:${vite.httpServer.address().port}`
  browser = await chromium.launch({
    headless: true,
    ...(process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH
      ? { executablePath: process.env.PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH }
      : {}),
  })
  page = await browser.newPage({ viewport: { width: 1280, height: 1000 } })
  page.on('pageerror', error => errors.push(error.message))
  await page.route('**/src/main.tsx*', route => route.fulfill({
    contentType: 'text/javascript',
    body: "import '/src/index.css'; import '/src/theme/base.css'; import '/src/theme/light.css';",
  }))
  await page.goto(url, { waitUntil: 'domcontentloaded' })
  await page.evaluate(async fixture => {
    const mod = await import(fixture)
    mod.mountInteractionProbe()
  }, fixturePath)
  await page.waitForSelector('.ProseMirror li')
})

after(async () => {
  await browser?.close()
  await vite?.close()
})

async function state() {
  return page.evaluate(async fixture => {
    const mod = await import(fixture)
    const value = mod.getState()
    const simplify = node => node ? {
      type: node.type,
      attrs: node.attrs,
      text: node.text,
      content: Array.isArray(node.content) ? node.content.map(simplify) : undefined,
    } : null
    return { ...value, json: simplify(value.json) }
  }, fixturePath)
}

async function reset() {
  await page.reload({ waitUntil: 'domcontentloaded' })
  await page.evaluate(async fixture => {
    const mod = await import(fixture)
    mod.mountInteractionProbe()
  }, fixturePath)
  await page.waitForFunction(() => document.querySelector('.ProseMirror')?.textContent?.includes('列表甲'))
  await page.waitForFunction(async () => {
    const mod = await import('/tests/fixtures/prismdocInteractionProbe.tsx')
    return mod.getState().hasEditor
  })
  await page.bringToFront()
  await page.evaluate(() => new Promise(resolve => {
    requestAnimationFrame(() => requestAnimationFrame(resolve))
  }))
  await page.waitForFunction(() => document.querySelector('.ProseMirror [data-node-id]') !== null)
}

test('Enter 分裂列表项，撤销/重做恢复文本与结构', async () => {
  await reset()
  const item = page.locator('.prismdoc-editor ol > li').first().locator('p').first()
  await item.click()
  await page.keyboard.press('End')
  await page.keyboard.type('甲补充')
  await page.keyboard.press('Enter')
  await page.keyboard.type('新列表项')
  await page.waitForTimeout(50)
  let current = await state()
  const items = current.json.content.find(node => node.type === 'orderedList').content
  assert.equal(items.length, 3)
  assert.match(JSON.stringify(items), /新列表项/)
  assert.equal(current.changeCount > 0, true)

  const undone = await page.evaluate(async fixture => (await import(fixture)).runCommand('undo'), fixturePath)
  assert.equal(undone, true)
  await page.waitForTimeout(50)
  current = await state()
  assert.doesNotMatch(JSON.stringify(current.json), /新列表项/)

  const redone = await page.evaluate(async fixture => (await import(fixture)).runCommand('redo'), fixturePath)
  assert.equal(redone, true)
  await page.waitForTimeout(50)
  current = await state()
  assert.match(JSON.stringify(current.json), /新列表项/)
})

test('Tab 缩进与 Shift-Tab 反缩进使用真实列表命令', async () => {
  await reset()
  const second = page.locator('.ProseMirror p', { hasText: '列表乙' }).first()
  assert.equal(await second.textContent(), '列表乙')
  await second.click({ position: { x: 20, y: 8 } })
  await page.waitForTimeout(100)
  assert.equal(await page.evaluate(async fixture => (await import(fixture)).selectedText(), fixturePath), '列表乙')
  await page.keyboard.press('End')
  await page.keyboard.press('Tab')
  await page.waitForTimeout(80)
  let current = await state()
  assert.match(JSON.stringify(current.json), /bulletList|orderedList/)
  const nestedAfterTab = await page.locator('.prismdoc-editor ol ol').count()
  assert.ok(nestedAfterTab >= 1, '第二项 Tab 后应形成嵌套列表')

  await page.keyboard.press('Shift+Tab')
  await page.waitForTimeout(80)
  const nestedAfterOutdent = await page.locator('.prismdoc-editor ol ol').count()
  assert.equal(nestedAfterOutdent, 0)
  current = await state()
  const ordered = current.json.content.find(node => node.type === 'orderedList')
  assert.equal(ordered.content.length, 2)
})

test('表格内 Enter 保留合并/列宽属性并新增段落', async () => {
  await reset()
  const cell = page.locator('.ProseMirror table tr').first().locator('td p, th p').first()
  await cell.click({ position: { x: 12, y: 8 } })
  await page.waitForTimeout(100)
  assert.equal(await page.evaluate(async fixture => (await import(fixture)).selectedText(), fixturePath), '甲')
  await page.keyboard.press('End')
  await page.keyboard.press('Enter')
  await page.waitForTimeout(50)
  await page.keyboard.type('第二段')
  await page.waitForTimeout(50)
  const current = await state()
  let table
  const walk = node => {
    if (node?.type === 'table') table = node
    node?.content?.forEach(walk)
  }
  walk(current.json)
  const firstCell = table.content[0].content[0]
  assert.equal(firstCell.attrs.colspan, 2)
  assert.deepEqual(firstCell.attrs.colwidth, [240, 180])
  assert.ok(firstCell.content.length >= 2)
  assert.match(JSON.stringify(firstCell), /第二段/)
  assert.equal(table.content[0].content[1].attrs.rowspan, 2)
})

test('外部内容替换同步编辑器且不触发 onChange 循环', async () => {
  await reset()
  const before = await state()
  await page.evaluate(async fixture => {
    const mod = await import(fixture)
    await mod.replaceExternalContent('外部新版本')
  }, fixturePath)
  await page.waitForTimeout(100)
  const after = await state()
  assert.match(JSON.stringify(after.json), /外部新版本/)
  assert.doesNotMatch(JSON.stringify(after.json), /列表甲/)
  assert.equal(after.changeCount, before.changeCount, 'setContent({emitUpdate:false}) 不应增加变更次数')
  assert.deepEqual(errors, [])
})
