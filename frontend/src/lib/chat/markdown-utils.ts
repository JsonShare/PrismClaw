import { classifyHtmlTag, sanitizeHtmlColor, sanitizeHtmlProperties } from './html-sanitize';

export type PreviewItem = { src: string; title?: string; label?: string };
export type PreviewSpec = { src?: string; title?: string; label?: string; items?: PreviewItem[] };
export type DataValue = string | number | boolean | null;
export type ColumnDef = { key: string; label?: string; type?: string };
export type DataSpec = { title?: string; filename?: string; sheetName?: string; columns?: Array<string | ColumnDef>; rows?: Array<DataValue[] | Record<string, DataValue>>; src?: string; groupBy?: string };

// ---------------------------------------------------------------------------
// 状态类表情 → 软底线性图标。
// 只替换有明确语义的表情，语气表情（🙂😂🎉）保持原样；代码块、链接内的
// 文本不处理。替换只发生在渲染层，消息原文与复制内容不受影响。
// ---------------------------------------------------------------------------

const EMOJI_ICONS: Record<string, { icon: string; tone: string }> = {
  '✅': { icon: 'check-circle', tone: 'success' },
  '❌': { icon: 'x-circle', tone: 'danger' },
  '⚠': { icon: 'alert-triangle', tone: 'warning' },
  '💡': { icon: 'lightbulb', tone: 'info' },
  '🔍': { icon: 'search', tone: 'info' },
  '📄': { icon: 'file-text', tone: 'violet' },
};

const EMOJI_CHARS = Object.keys(EMOJI_ICONS);
// 非捕获组：所有候选字符都统一接受可选 VS16（\uFE0F）
const EMOJI_TEST_RE = new RegExp(`(?:${EMOJI_CHARS.join('|')})\\uFE0F?`);
// 捕获组用于提取 base emoji 键；g 标志配合 .exec() 循环；[ \\t]? 吞掉表情后一个空格/制表符
const EMOJI_SPLIT_RE = new RegExp(`(${EMOJI_CHARS.join('|')})\\uFE0F?[ \\t]?`, 'g');
const EMOJI_SKIP_TAGS = new Set(['code', 'pre', 'a', 'script', 'style', 'svg', 'math', 'kbd']);

function emojiNodes(value: string): any[] {
  const nodes: any[] = [];
  let cursor = 0;
  EMOJI_SPLIT_RE.lastIndex = 0;
  for (let match = EMOJI_SPLIT_RE.exec(value); match; match = EMOJI_SPLIT_RE.exec(value)) {
    if (match.index > cursor) nodes.push({ type: 'text', value: value.slice(cursor, match.index) });
    nodes.push({
      type: 'element',
      tagName: 'span',
      properties: {
        dataMdIcon: EMOJI_ICONS[match[1]].icon,
        dataMdTone: EMOJI_ICONS[match[1]].tone,
      },
      children: [],
    });
    cursor = match.index + match[0].length;
  }
  if (cursor < value.length) nodes.push({ type: 'text', value: value.slice(cursor) });
  return nodes;
}

export function rehypeEmojiIcons() {
  return (tree: any) => {
    const visit = (node: any, skip: boolean) => {
      if (!Array.isArray(node?.children)) return;
      const tag = String(node.tagName || '').toLowerCase();
      const nextSkip = skip || EMOJI_SKIP_TAGS.has(tag);
      const next: any[] = [];
      for (const child of node.children) {
        if (child?.type === 'text' && !nextSkip && typeof child.value === 'string' && EMOJI_TEST_RE.test(child.value)) {
          next.push(...emojiNodes(child.value));
          continue;
        }
        visit(child, nextSkip);
        next.push(child);
      }
      node.children = next;
    };
    visit(tree, false);
  };
}

// ---------------------------------------------------------------------------
// iframe HTML 路径 emoji 替换：对 HTML 字符串做正则替换，跳过 code/pre/script/style
// ---------------------------------------------------------------------------

// lucide 线性图标的内联 SVG（与 MarkdownEmojiIcon 使用的 lucide-react 组件一一对应）
const EMOJI_HTML_ICONS: Record<string, { icon: string; tone: string; svg: string }> = {
  '✅': {
    icon: 'check-circle',
    tone: 'success',
    svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"></circle><path d="m9 12 2 2 4-4"></path></svg>',
  },
  '❌': {
    icon: 'x-circle',
    tone: 'danger',
    svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="10"></circle><path d="m15 9-6 6"></path><path d="m9 9 6 6"></path></svg>',
  },
  '⚠': {
    icon: 'alert-triangle',
    tone: 'warning',
    svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3Z"></path><path d="M12 9v4"></path><path d="M12 17h.01"></path></svg>',
  },
  '💡': {
    icon: 'lightbulb',
    tone: 'info',
    svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 14c.2-1 .7-1.7 1.5-2.5 1-.9 1.5-2.2 1.5-3.5A6 6 0 0 0 6 8c0 1 .2 2.2 1.5 3.5.7.7 1.3 1.5 1.5 2.5"></path><path d="M9 18h6"></path><path d="M10 22h4"></path></svg>',
  },
  '🔍': {
    icon: 'search',
    tone: 'info',
    svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><circle cx="11" cy="11" r="8"></circle><path d="m21 21-4.3-4.3"></path></svg>',
  },
  '📄': {
    icon: 'file-text',
    tone: 'violet',
    svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z"></path><path d="M14 2v4a2 2 0 0 0 2 2h4"></path><path d="M10 9H8"></path><path d="M16 13H8"></path><path d="M16 17H8"></path></svg>',
  },
};

const EMOJI_HTML_CHARS = Object.keys(EMOJI_HTML_ICONS);
const EMOJI_HTML_RE = new RegExp(`(${EMOJI_HTML_CHARS.join('|')})\\uFE0F?[ \\t]?`, 'g');
// 跳过的标签：code / pre / script / style，匹配开标签（含可能的属性）到对应闭标签
const HTML_SKIP_TAGS = ['code', 'pre', 'script', 'style'];

/**
 * 对 HTML 字符串做 emoji → 软底徽章内联 SVG 的替换。
 * 跳过 <code>、<pre>、<script>、<style> 标签内的内容。
 */
export function replaceEmojiIconsInHtml(html: string): string {
  let result = '';
  let cursor = 0;
  // 按 startIndex 排序所有 skip 区间
  type SkipRange = { start: number; end: number };
  const skipRanges: SkipRange[] = [];
  for (const tag of HTML_SKIP_TAGS) {
    const openRe = new RegExp(`<${tag}[\\s/>]`, 'gi');
    let match;
    openRe.lastIndex = 0;
    while ((match = openRe.exec(html)) !== null) {
      const tagStart = match.index;
      // 找到闭合标签 </tag>
      const closeRe = new RegExp(`</${tag}>`, 'gi');
      closeRe.lastIndex = openRe.lastIndex;
      const closeMatch = closeRe.exec(html);
      if (closeMatch) {
        skipRanges.push({ start: tagStart, end: closeMatch.index + closeMatch[0].length });
      } else {
        // 没有闭合标签，取到字符串末尾
        skipRanges.push({ start: tagStart, end: html.length });
      }
    }
  }
  skipRanges.sort((a, b) => a.start - b.start);

  // 遍历 emoji 匹配，落在 skip 区间里的跳过
  EMOJI_HTML_RE.lastIndex = 0;
  for (let match = EMOJI_HTML_RE.exec(html); match; match = EMOJI_HTML_RE.exec(html)) {
    const emojiStart = match.index;
    const emojiEnd = match.index + match[0].length;
    // 检查是否落在某个 skip 区间内
    const inSkip = skipRanges.some((r) => emojiStart >= r.start && emojiStart < r.end);
    if (inSkip) continue;
    // 追加从上次 cursor 到 emoji 起点的内容
    if (emojiStart > cursor) result += html.slice(cursor, emojiStart);
    const baseEmoji = match[1];
    const spec = EMOJI_HTML_ICONS[baseEmoji];
    if (spec) {
      result += `<span class="md-emoji" data-tone="${spec.tone}">${spec.svg}</span>`;
    } else {
      result += match[0];
    }
    cursor = emojiEnd;
  }
  if (cursor < html.length) result += html.slice(cursor);
  return result;
}

/** iframe 内联 CSS，与外层 .md-emoji 样式对齐 */
export const MD_EMOJI_IFRAME_CSS = `
.md-emoji{--md-emoji-color:#59636e;display:inline-flex;align-items:center;justify-content:center;width:1em;height:1em;margin-right:.25em;border-radius:.22em;background:color-mix(in srgb,var(--md-emoji-color) 16%,transparent);color:var(--md-emoji-color);vertical-align:-.12em;line-height:1}
.md-emoji>svg{width:.7em;height:.7em;display:block}
.md-emoji[data-tone="success"]{--md-emoji-color:var(--color-text-success)}
.md-emoji[data-tone="warning"]{--md-emoji-color:var(--color-text-warning)}
.md-emoji[data-tone="danger"]{--md-emoji-color:var(--color-text-danger)}
.md-emoji[data-tone="info"]{--md-emoji-color:var(--color-text-info)}
.md-emoji[data-tone="violet"]{--md-emoji-color:#7a4dd6}
@media (prefers-color-scheme:dark){.md-emoji[data-tone="violet"]{--md-emoji-color:#a78bfa}}`;

export function normalizePreviewSpec(source: string): PreviewSpec | null {
  let parsed: any;
  try {
    parsed = JSON.parse(source);
  } catch {
    return null;
  }
  if (!parsed || typeof parsed !== 'object') return null;
  const items = Array.isArray(parsed.items)
    ? parsed.items.filter((item: any) => item && typeof item.src === 'string' && item.src.trim()).map((item: any) => ({ ...item, src: item.src.trim() }))
    : undefined;
  if (items?.length) return { ...parsed, items };
  if (typeof parsed.src !== 'string' || !parsed.src.trim()) return null;
  return { ...parsed, src: parsed.src.trim() };
}

function hastText(node: any): string {
  if (!node) return '';
  if (node.type === 'text') return String(node.value ?? '');
  return Array.isArray(node.children) ? node.children.map(hastText).join('') : '';
}

// ---------------------------------------------------------------------------
// Annotate table cells with their header text as `data-label`.
// Narrow screens turn multi-column tables into card lists (see index.css), but
// pure CSS cannot know which header a cell belongs to, so the label has to be
// baked into the HTML here.
// ---------------------------------------------------------------------------
export function rehypeTableLabels() {
  return (tree: any) => {
    const annotate = (table: any) => {
      const sections: any[] = table.children || [];
      const headRow = sections.find((section) => section.tagName === 'thead')?.children?.find((child: any) => child.tagName === 'tr');
      const labels: string[] = (headRow?.children || []).map((cell: any) => hastText(cell).trim());
      if (!labels.some(Boolean)) return;
      for (const section of sections) {
        for (const row of section.children || []) {
          if (row.tagName !== 'tr') continue;
          (row.children || []).forEach((cell: any, index: number) => {
            if (cell.tagName !== 'td' && cell.tagName !== 'th') return;
            const label = labels[index];
            if (!label) return;
            cell.properties = { ...(cell.properties || {}), dataLabel: label };
          });
        }
      }
    };
    const visit = (node: any) => {
      if (node?.tagName === 'table') annotate(node);
      if (Array.isArray(node?.children)) node.children.forEach(visit);
    };
    visit(tree);
  };
}

// ---------------------------------------------------------------------------
// 正文内联 HTML 白名单：规则定义在 ./html-sanitize（显示路径与导出路径共用）。
// rehypeSafeHtml 只负责在 hast 树上应用同一套动作，不再持有第二份白名单。
// ---------------------------------------------------------------------------

export function rehypeSafeHtml() {
  return (tree: any) => {
    const visit = (node: any) => {
      if (!Array.isArray(node?.children)) return;
      const next: any[] = [];
      for (const child of node.children) {
        if (child?.type !== 'element') {
          visit(child);
          next.push(child);
          continue;
        }
        const tag = String(child.tagName || '').toLowerCase();
        const action = classifyHtmlTag(tag, child.properties);
        if (action === 'drop') continue;
        if (action === 'font') {
          const color = sanitizeHtmlColor(child.properties?.color);
          child.tagName = 'span';
          child.properties = color ? { style: `color: ${color}` } : {};
          visit(child);
          next.push(child);
          continue;
        }
        if (action === 'unwrap') {
          visit(child);
          next.push(...(child.children || []));
          continue;
        }
        if (action === 'checkbox') {
          child.properties = {
            type: 'checkbox',
            disabled: true,
            ...(child.properties?.checked ? { checked: true } : {}),
          };
          next.push(child);
          continue;
        }
        child.properties = sanitizeHtmlProperties(child.properties);
        visit(child);
        next.push(child);
      }
      node.children = next;
    };
    visit(tree);
  };
}

// ---------------------------------------------------------------------------
// 语义提示块：> [!NOTE] / [!TIP] / [!WARNING] … → 带语义色的 callout
// 只在 rehypeSafeHtml 之后运行，避免 data-alert 被白名单过滤掉。
// ---------------------------------------------------------------------------

const ALERT_KINDS: Record<string, 'info' | 'success' | 'warning'> = {
  note: 'info', info: 'info', important: 'info',
  tip: 'success', success: 'success',
  warning: 'warning', caution: 'warning', danger: 'warning',
};

export function rehypeSemanticAlerts() {
  return (tree: any) => {
    const visit = (node: any) => {
      if (!Array.isArray(node?.children)) return;
      for (const child of node.children) {
        if (child?.type === 'element' && String(child.tagName || '').toLowerCase() === 'blockquote') {
          const paragraph = child.children?.find((item: any) => item?.type === 'element' && item.tagName === 'p');
          const text = paragraph?.children?.find((item: any) => item?.type === 'text');
          const matched = typeof text?.value === 'string' ? /^\s*\[!(\w+)\]\s*/.exec(text.value) : null;
          let kind = matched ? ALERT_KINDS[matched[1].toLowerCase()] : undefined;
          if (matched) text.value = text.value.slice(matched[0].length);
          // LLM 常写「> ⚠️ **重要提示**：…」而不是 GitHub alert 语法。
          // 本插件运行在 rehypeEmojiIcons 之前，⚠️ 仍是文本节点；识别后只标语义，
          // 不吞掉 emoji——它是内容的一部分，要继续渲染成图标。
          if (!kind && typeof text?.value === 'string' && /^\s*⚠\uFE0F?\s*/.test(text.value)) {
            kind = 'warning';
          }
          if (kind) {
            child.properties = { ...(child.properties || {}), 'data-alert': kind };
          }
        }
        visit(child);
      }
    };
    visit(tree);
  };
}

export function normalizeDataSpec(spec: DataSpec | null): { columns: string[]; columnDefs: Array<{ key: string; label: string; type: string }>; rows: DataValue[][] } {
  const rows = Array.isArray(spec?.rows) ? spec.rows : [];
  const objectColumns = rows.flatMap((row: any) => row && !Array.isArray(row) && typeof row === 'object' ? Object.keys(row) : []);
  const rawColumns = Array.isArray(spec?.columns) && spec!.columns!.length ? spec!.columns! : Array.from(new Set(objectColumns));
  const columnDefs: Array<{ key: string; label: string; type: string }> = rawColumns.map((column, index) => {
    if (column && typeof column === 'object' && !Array.isArray(column)) {
      const key = String(column.key || column.label || `column_${index + 1}`);
      return { key, label: String(column.label || key), type: String(column.type || 'text') };
    }
    const key = String(column);
    return { key, label: key, type: 'text' };
  });
  const columns: string[] = columnDefs.map((column) => column.label);
  const normalizedRows = rows.map((row: any) => Array.isArray(row)
    ? columnDefs.map((_, index) => row[index] ?? null)
    : columnDefs.map((column) => row?.[column.key] ?? null));
  return { columns, columnDefs, rows: normalizedRows };
}
