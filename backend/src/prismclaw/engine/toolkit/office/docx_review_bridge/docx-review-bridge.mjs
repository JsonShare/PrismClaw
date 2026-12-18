import fs from 'node:fs/promises'
import {
  DocxReviewer,
  createReviewerBridge,
  executeToolCall,
} from '@eigenpal/docx-editor-agents'

function parseArgs(argv) {
  const args = {}
  for (let i = 0; i < argv.length; i += 1) {
    const token = argv[i]
    if (!token.startsWith('--')) continue
    const key = token.slice(2)
    const value = argv[i + 1]
    if (value && !value.startsWith('--')) {
      args[key] = value
      i += 1
    } else {
      args[key] = 'true'
    }
  }
  return args
}

function fail(message, code = 'DOCX_REVIEW_BRIDGE_ERROR') {
  process.stdout.write(JSON.stringify({ ok: false, code, error: message }))
  process.exit(1)
}

async function readDocumentText(reviewer) {
  const bridge = createReviewerBridge(reviewer)
  const result = executeToolCall('read_document', {}, bridge)
  if (!result?.success) {
    throw new Error(String(result?.error || 'read_document failed'))
  }
  return String(result.data ?? '')
}

// 段内换行/制表符不能以字面字符留在 w:t：OOXML 的行内断行是 <w:br/>，而编辑器
// 布局把 w:t 当单行测量、固定行高渲染，字面 \n 会在行盒内裂行溢出，与相邻行
// 叠印。库的 replace/insert API 只收纯文本，故在序列化前把文本项拆成
// text/break/tab 项序列（须在全部操作完成后执行，避免破坏 search 的文本匹配）。
function splitTextBreaks(value) {
  if (Array.isArray(value)) {
    for (let i = 0; i < value.length; i += 1) {
      const item = value[i]
      if (item && item.type === 'text' && typeof item.text === 'string' && /[\r\n\t]/.test(item.text)) {
        const pieces = []
        for (const part of item.text.split(/(\r\n|\r|\n|\t)/)) {
          if (part === '\r\n' || part === '\r' || part === '\n') pieces.push({ type: 'break' })
          else if (part === '\t') pieces.push({ type: 'tab' })
          else if (part !== '') pieces.push({ ...item, text: part })
        }
        value.splice(i, 1, ...pieces)
        i += pieces.length - 1
      } else if (item && typeof item === 'object') {
        splitTextBreaks(item)
      }
    }
    return
  }
  if (value && typeof value === 'object') {
    for (const key of Object.keys(value)) {
      if (key === 'originalBuffer') continue
      splitTextBreaks(value[key])
    }
  }
}

function indexParagraphs(content) {
  // Match DocxReviewer's paragraphIndex traversal, including table cells.
  const indexes = new Map()
  let index = 0
  for (const block of content) {
    if (block.type === 'paragraph') {
      indexes.set(String(index), index)
      if (block.paraId) indexes.set(block.paraId, index)
      index += 1
    } else if (block.type === 'table') {
      for (const row of block.rows) {
        for (const cell of row.cells) {
          for (const paragraph of cell.content) {
            if (paragraph.type !== 'paragraph') continue
            indexes.set(String(index), index)
            if (paragraph.paraId) indexes.set(paragraph.paraId, index)
            index += 1
          }
        }
      }
    } else {
      index += 1
    }
  }
  return indexes
}

function validateOperations(operations) {
  if (!Array.isArray(operations) || operations.length === 0) {
    throw new Error('operations must be a non-empty array')
  }
  const supported = new Set(['suggest_change', 'insert_before'])
  for (const operation of operations) {
    if (!operation || typeof operation !== 'object') {
      throw new Error('every operation must be an object')
    }
    const op = String(operation.op ?? '')
    const ref = String(operation.ref ?? '')
    if (!supported.has(op)) {
      throw new Error(`Unsupported docx op: ${op}. Supported: suggest_change, insert_before.`)
    }
    if (!ref) {
      throw new Error(`DOCX ${op} requires a paraId ref`)
    }
    if (typeof operation.search !== 'string' || operation.search.length === 0) {
      throw new Error(`DOCX ${op} requires non-empty string search for ${ref}`)
    }
    if (op === 'suggest_change' && typeof operation.replaceWith !== 'string') {
      throw new Error(`DOCX suggest_change requires string replaceWith for ${ref}`)
    }
    if (op === 'insert_before' && (
      typeof operation.insertText !== 'string' || operation.insertText.length === 0
    )) {
      throw new Error(`DOCX insert_before requires non-empty string insertText for ${ref}`)
    }
  }
}

function summarizeOperations(operations) {
  let insertions = 0
  let deletions = 0
  const noteParts = []

  for (const operation of operations) {
    const op = String(operation.op ?? '')
    const ref = String(operation.ref ?? '')
    if (op === 'insert_before') {
      insertions += String(operation.insertText ?? '').length
    } else {
      const before = typeof operation.search === 'string' ? operation.search : ''
      const after = typeof operation.replaceWith === 'string' ? operation.replaceWith : ''
      insertions += after.length
      deletions += before.length
    }
    noteParts.push(`${op} ${ref}`)
  }

  return {
    insertions,
    deletions,
    note: noteParts.join('; '),
  }
}

async function readMode(inputPath) {
  if (!inputPath) fail('Missing --input')
  const buffer = await fs.readFile(inputPath)
  const arrayBuffer = buffer.buffer.slice(buffer.byteOffset, buffer.byteOffset + buffer.byteLength)
  const reviewer = await DocxReviewer.fromBuffer(arrayBuffer, 'PrismClaw Agent')
  const text = await readDocumentText(reviewer)
  process.stdout.write(JSON.stringify({ ok: true, text }))
}

async function buildMode(inputPath, operationsPath, outputPath, author) {
  if (!inputPath) fail('Missing --input')
  if (!operationsPath) fail('Missing --operations')
  if (!outputPath) fail('Missing --output')

  const rawInput = await fs.readFile(inputPath)
  const inputBuffer = rawInput.buffer.slice(rawInput.byteOffset, rawInput.byteOffset + rawInput.byteLength)
  const operations = JSON.parse(await fs.readFile(operationsPath, 'utf-8'))

  validateOperations(operations)

  const reviewer = await DocxReviewer.fromBuffer(inputBuffer, author || 'PrismClaw Agent')
  const paragraphIndexes = indexParagraphs(reviewer.toDocument().package.document.content)

  const operationFailures = []
  const appliedFindingIds = []
  for (const operation of operations) {
    const findingId = String(operation.findingId || '')
    const paraId = String(operation.ref)
    try {
      const paragraphIndex = paragraphIndexes.get(paraId)
      if (paragraphIndex === undefined) {
        throw new Error(`Unknown DOCX paraId: ${paraId}`)
      }
      const search = String(operation.search)
      const changesBefore = reviewer.getChanges().length
      if (operation.op === 'insert_before') {
        reviewer.proposeInsertion({
          paragraphIndex,
          search,
          position: 'before',
          insertText: String(operation.insertText),
          author: author || 'PrismClaw Agent',
        })
      } else if (String(operation.replaceWith) === '') {
        // suggest_change + 空 replaceWith = 纯删除；replace() 会多包一个空插入。
        reviewer.proposeDeletion({
          paragraphIndex,
          search,
          author: author || 'PrismClaw Agent',
        })
      } else {
        reviewer.replace({
          paragraphIndex,
          search,
          replaceWith: String(operation.replaceWith),
          author: author || 'PrismClaw Agent',
        })
      }
      if (reviewer.getChanges().length <= changesBefore) {
        throw new Error('DOCX operation produced no tracked change')
      }
      appliedFindingIds.push(findingId)
    } catch (error) {
      operationFailures.push({
        findingId,
        ref: paraId,
        error: String(error?.message || error),
      })
    }
  }

  // 所有操作完成后统一拆断行：过早拆会改变 run 文本、破坏 search 匹配。
  splitTextBreaks(reviewer.toDocument().package)
  const outputBuffer = await reviewer.toBuffer()
  await fs.writeFile(outputPath, Buffer.from(outputBuffer))

  const summary = summarizeOperations(operations)
  const pendingChanges = reviewer.getChanges().length
  process.stdout.write(
    JSON.stringify({
      ok: true,
      pending_changes: pendingChanges,
      insertions: summary.insertions,
      deletions: summary.deletions,
      note: summary.note,
      operation_failures: operationFailures,
      applied_finding_ids: appliedFindingIds,
    }),
  )
}

async function main() {
  const [mode] = process.argv.slice(2)
  const args = parseArgs(process.argv.slice(3))

  try {
    if (mode === 'read') {
      await readMode(args.input)
      return
    }
    if (mode === 'build') {
      await buildMode(args.input, args.operations, args.output, args.author)
      return
    }
    fail(`Unsupported mode: ${String(mode)}`)
  } catch (error) {
    fail(error instanceof Error ? error.message : String(error))
  }
}

await main()
