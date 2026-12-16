import { classifyHtmlTag, sanitizeHtmlColor, sanitizeHtmlProperties } from './html-sanitize';

export type PreviewItem = { src: string; title?: string; label?: string };
export type PreviewSpec = { src?: string; title?: string; label?: string; items?: PreviewItem[] };
export type DataValue = string | number | boolean | null;
export type ColumnDef = { key: string; label?: string; type?: string };
export type DataSpec = { title?: string; filename?: string; sheetName?: string; columns?: Array<string | ColumnDef>; rows?: Array<DataValue[] | Record<string, DataValue>>; src?: string; groupBy?: string };

// ---------------------------------------------------------------------------
// 正文表情 → 软底线性图标（统一视觉语言，杜绝原生彩色 emoji 混入）。
// 命中语义表用专属图标，未命中用中性兜底；代码块、链接、行内代码不处理。
// 替换只发生在渲染层，消息原文与复制内容不受影响。
// ---------------------------------------------------------------------------

/**
 * emoji → 软底线性图标的单一真源。
 *
 * 三条渲染路径（Markdown hast / iframe HTML / React 组件）都从这里派生，
 * 新增一个语义 emoji 只需改这一处。所有 emoji 一律走图标：命中用专属图标，
 * 未命中用中性兜底 —— 绝不让原生彩色 emoji 漏进正文造成风格混用。
 */
type EmojiSpec = { icon: string; tone: string; label: string };

const EMOJI_SPEC: Record<string, EmojiSpec> = {
  "✅": { icon: "check-circle", tone: "success", label: "完成" },
  "❌": { icon: "x-circle", tone: "danger", label: "失败" },
  "⚠": { icon: "alert-triangle", tone: "warning", label: "注意" },
  "💡": { icon: "lightbulb", tone: "info", label: "提示" },
  "🔍": { icon: "search", tone: "info", label: "检索" },
  "📄": { icon: "file-text", tone: "violet", label: "文档" },
  "📊": { icon: "chart-column", tone: "info", label: "数据分析" },
  "⚖": { icon: "scale", tone: "info", label: "法律支持" },
  "✍": { icon: "pen-line", tone: "violet", label: "内容创作" },
  "📋": { icon: "clipboard-list", tone: "violet", label: "清单" },
  "📁": { icon: "folder", tone: "info", label: "文件夹" },
  "📎": { icon: "paperclip", tone: "info", label: "附件" },
  "📌": { icon: "pin", tone: "info", label: "标记" },
  "🔗": { icon: "link", tone: "info", label: "链接" },
  "🔒": { icon: "lock", tone: "info", label: "安全" },
  "🛡": { icon: "shield", tone: "info", label: "防护" },
  "🎯": { icon: "target", tone: "info", label: "目标" },
  "⏰": { icon: "clock", tone: "info", label: "时间" },
  "📅": { icon: "calendar-days", tone: "info", label: "日程" },
  "💬": { icon: "message-circle", tone: "info", label: "消息" },
  "📧": { icon: "mail", tone: "info", label: "邮件" },
  "🌐": { icon: "globe", tone: "info", label: "网络" },
  "📚": { icon: "book-open", tone: "info", label: "资料" },
  "🎓": { icon: "graduation-cap", tone: "info", label: "教育" },
  "💼": { icon: "briefcase", tone: "info", label: "商务" },
  "💰": { icon: "wallet", tone: "info", label: "财务" },
  "🔧": { icon: "wrench", tone: "info", label: "工具" },
  "⚙": { icon: "settings", tone: "info", label: "设置" },
  "❗": { icon: "circle-alert", tone: "warning", label: "警告" },
  "❓": { icon: "circle-help", tone: "info", label: "问题" },
  "⭐": { icon: "star", tone: "violet", label: "重点" },
  "🔥": { icon: "flame", tone: "warning", label: "热门" },
  "✨": { icon: "sparkles", tone: "violet", label: "特色" },
  "❤": { icon: "heart", tone: "danger", label: "喜爱" },
  "👍": { icon: "thumbs-up", tone: "success", label: "赞" },
  "🎉": { icon: "party-popper", tone: "violet", label: "庆祝" },
  "🙂": { icon: "smile", tone: "info", label: "微笑" },
};

/** 未命中语义表时的中性兜底图标。 */
const EMOJI_FALLBACK: EmojiSpec = { icon: 'sparkles', tone: 'neutral', label: '内容' };

/** 图标名 → 内联 SVG（lucide 线性图标，与 React 端同名图标一一对应）。 */
const EMOJI_ICON_SVG: Record<string, string> = {
  "check-circle": "<circle cx=\"12\" cy=\"12\" r=\"10\"></circle><path d=\"m9 12 2 2 4-4\"></path>",
  "x-circle": "<circle cx=\"12\" cy=\"12\" r=\"10\"></circle><path d=\"m15 9-6 6\"></path><path d=\"m9 9 6 6\"></path>",
  "alert-triangle": "<path d=\"m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3\"></path><path d=\"M12 9v4\"></path><path d=\"M12 17h.01\"></path>",
  "lightbulb": "<path d=\"M15 14c.2-1 .7-1.7 1.5-2.5 1-.9 1.5-2.2 1.5-3.5A6 6 0 0 0 6 8c0 1 .2 2.2 1.5 3.5.7.7 1.3 1.5 1.5 2.5\"></path><path d=\"M9 18h6\"></path><path d=\"M10 22h4\"></path>",
  "search": "<path d=\"m21 21-4.34-4.34\"></path><circle cx=\"11\" cy=\"11\" r=\"8\"></circle>",
  "file-text": "<path d=\"M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7Z\"></path><path d=\"M14 2v4a2 2 0 0 0 2 2h4\"></path><path d=\"M10 9H8\"></path><path d=\"M16 13H8\"></path><path d=\"M16 17H8\"></path>",
  "chart-column": "<path d=\"M3 3v16a2 2 0 0 0 2 2h16\"></path><path d=\"M18 17V9\"></path><path d=\"M13 17V5\"></path><path d=\"M8 17v-3\"></path>",
  "scale": "<path d=\"m16 16 3-8 3 8c-.87.65-1.92 1-3 1s-2.13-.35-3-1Z\"></path><path d=\"m2 16 3-8 3 8c-.87.65-1.92 1-3 1s-2.13-.35-3-1Z\"></path><path d=\"M7 21h10\"></path><path d=\"M12 3v18\"></path><path d=\"M3 7h2c2 0 5-1 7-2 2 1 5 2 7 2h2\"></path>",
  "pen-line": "<path d=\"M12 20h9\"></path><path d=\"M16.376 3.622a1 1 0 0 1 3.002 3.002L7.368 18.635a2 2 0 0 1-.855.506l-2.872.838a.5.5 0 0 1-.62-.62l.838-2.872a2 2 0 0 1 .506-.854z\"></path>",
  "clipboard-list": "<rect width=\"8\" height=\"4\" x=\"8\" y=\"2\" rx=\"1\" ry=\"1\"></rect><path d=\"M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2\"></path><path d=\"M12 11h4\"></path><path d=\"M12 16h4\"></path><path d=\"M8 11h.01\"></path><path d=\"M8 16h.01\"></path>",
  "folder": "<path d=\"M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z\"></path>",
  "paperclip": "<path d=\"M13.234 20.252 21 12.3\"></path><path d=\"m16 6-8.414 8.586a2 2 0 0 0 0 2.828 2 2 0 0 0 2.828 0l8.414-8.586a4 4 0 0 0 0-5.656 4 4 0 0 0-5.656 0l-8.415 8.585a6 6 0 1 0 8.486 8.486\"></path>",
  "pin": "<path d=\"M12 17v5\"></path><path d=\"M9 10.76a2 2 0 0 1-1.11 1.79l-1.78.9A2 2 0 0 0 5 15.24V16a1 1 0 0 0 1 1h12a1 1 0 0 0 1-1v-.76a2 2 0 0 0-1.11-1.79l-1.78-.9A2 2 0 0 1 15 10.76V7a1 1 0 0 1 1-1 2 2 0 0 0 0-4H8a2 2 0 0 0 0 4 1 1 0 0 1 1 1z\"></path>",
  "link": "<path d=\"M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71\"></path><path d=\"M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71\"></path>",
  "lock": "<rect width=\"18\" height=\"11\" x=\"3\" y=\"11\" rx=\"2\" ry=\"2\"></rect><path d=\"M7 11V7a5 5 0 0 1 10 0v4\"></path>",
  "shield": "<path d=\"M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z\"></path>",
  "target": "<circle cx=\"12\" cy=\"12\" r=\"10\"></circle><circle cx=\"12\" cy=\"12\" r=\"6\"></circle><circle cx=\"12\" cy=\"12\" r=\"2\"></circle>",
  "clock": "<circle cx=\"12\" cy=\"12\" r=\"10\"></circle><polyline points=\"12 6 12 12 16 14\"></polyline>",
  "calendar-days": "<path d=\"M8 2v4\"></path><path d=\"M16 2v4\"></path><rect width=\"18\" height=\"18\" x=\"3\" y=\"4\" rx=\"2\"></rect><path d=\"M3 10h18\"></path><path d=\"M8 14h.01\"></path><path d=\"M12 14h.01\"></path><path d=\"M16 14h.01\"></path><path d=\"M8 18h.01\"></path><path d=\"M12 18h.01\"></path><path d=\"M16 18h.01\"></path>",
  "message-circle": "<path d=\"M7.9 20A9 9 0 1 0 4 16.1L2 22Z\"></path>",
  "mail": "<path d=\"m22 7-8.991 5.727a2 2 0 0 1-2.009 0L2 7\"></path><rect x=\"2\" y=\"4\" width=\"20\" height=\"16\" rx=\"2\"></rect>",
  "globe": "<circle cx=\"12\" cy=\"12\" r=\"10\"></circle><path d=\"M12 2a14.5 14.5 0 0 0 0 20 14.5 14.5 0 0 0 0-20\"></path><path d=\"M2 12h20\"></path>",
  "book-open": "<path d=\"M12 7v14\"></path><path d=\"M3 18a1 1 0 0 1-1-1V4a1 1 0 0 1 1-1h5a4 4 0 0 1 4 4 4 4 0 0 1 4-4h5a1 1 0 0 1 1 1v13a1 1 0 0 1-1 1h-6a3 3 0 0 0-3 3 3 3 0 0 0-3-3z\"></path>",
  "graduation-cap": "<path d=\"M21.42 10.922a1 1 0 0 0-.019-1.838L12.83 5.18a2 2 0 0 0-1.66 0L2.6 9.08a1 1 0 0 0 0 1.832l8.57 3.908a2 2 0 0 0 1.66 0z\"></path><path d=\"M22 10v6\"></path><path d=\"M6 12.5V16a6 3 0 0 0 12 0v-3.5\"></path>",
  "briefcase": "<path d=\"M16 20V4a2 2 0 0 0-2-2h-4a2 2 0 0 0-2 2v16\"></path><rect width=\"20\" height=\"14\" x=\"2\" y=\"6\" rx=\"2\"></rect>",
  "wallet": "<path d=\"M19 7V4a1 1 0 0 0-1-1H5a2 2 0 0 0 0 4h15a1 1 0 0 1 1 1v4h-3a2 2 0 0 0 0 4h3a1 1 0 0 0 1-1v-2a1 1 0 0 0-1-1\"></path><path d=\"M3 5v14a2 2 0 0 0 2 2h15a1 1 0 0 0 1-1v-4\"></path>",
  "wrench": "<path d=\"M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z\"></path>",
  "settings": "<path d=\"M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z\"></path><circle cx=\"12\" cy=\"12\" r=\"3\"></circle>",
  "circle-alert": "<circle cx=\"12\" cy=\"12\" r=\"10\"></circle><line x1=\"12\" x2=\"12\" y1=\"8\" y2=\"12\"></line><line x1=\"12\" x2=\"12.01\" y1=\"16\" y2=\"16\"></line>",
  "circle-help": "<circle cx=\"12\" cy=\"12\" r=\"10\"></circle><path d=\"M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3\"></path><path d=\"M12 17h.01\"></path>",
  "star": "<path d=\"M11.525 2.295a.53.53 0 0 1 .95 0l2.31 4.679a2.123 2.123 0 0 0 1.595 1.16l5.166.756a.53.53 0 0 1 .294.904l-3.736 3.638a2.123 2.123 0 0 0-.611 1.878l.882 5.14a.53.53 0 0 1-.771.56l-4.618-2.428a2.122 2.122 0 0 0-1.973 0L6.396 21.01a.53.53 0 0 1-.77-.56l.881-5.139a2.122 2.122 0 0 0-.611-1.879L2.16 9.795a.53.53 0 0 1 .294-.906l5.165-.755a2.122 2.122 0 0 0 1.597-1.16z\"></path>",
  "flame": "<path d=\"M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.38-.5-2-1-3-1.072-2.143-.224-4.054 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.153.433-2.294 1-3a2.5 2.5 0 0 0 2.5 2.5z\"></path>",
  "sparkles": "<path d=\"M9.937 15.5A2 2 0 0 0 8.5 14.063l-6.135-1.582a.5.5 0 0 1 0-.962L8.5 9.936A2 2 0 0 0 9.937 8.5l1.582-6.135a.5.5 0 0 1 .963 0L14.063 8.5A2 2 0 0 0 15.5 9.937l6.135 1.581a.5.5 0 0 1 0 .964L15.5 14.063a2 2 0 0 0-1.437 1.437l-1.582 6.135a.5.5 0 0 1-.963 0z\"></path><path d=\"M20 3v4\"></path><path d=\"M22 5h-4\"></path><path d=\"M4 17v2\"></path><path d=\"M5 18H3\"></path>",
  "heart": "<path d=\"M19 14c1.49-1.46 3-3.21 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.76 0-3 .5-4.5 2-1.5-1.5-2.74-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4.05 3 5.5l7 7Z\"></path>",
  "thumbs-up": "<path d=\"M7 10v12\"></path><path d=\"M15 5.88 14 10h5.83a2 2 0 0 1 1.92 2.56l-2.33 8A2 2 0 0 1 17.5 22H4a2 2 0 0 1-2-2v-8a2 2 0 0 1 2-2h2.76a2 2 0 0 0 1.79-1.11L12 2a3.13 3.13 0 0 1 3 3.88Z\"></path>",
  "party-popper": "<path d=\"M5.8 11.3 2 22l10.7-3.79\"></path><path d=\"M4 3h.01\"></path><path d=\"M22 8h.01\"></path><path d=\"M15 2h.01\"></path><path d=\"M22 20h.01\"></path><path d=\"m22 2-2.24.75a2.9 2.9 0 0 0-1.96 3.12c.1.86-.57 1.63-1.45 1.63h-.38c-.86 0-1.6.6-1.76 1.44L14 10\"></path><path d=\"m22 13-.82-.33c-.86-.34-1.82.2-1.98 1.11c-.11.7-.72 1.22-1.43 1.22H17\"></path><path d=\"m11 2 .33.82c.34.86-.2 1.82-1.11 1.98C9.52 4.9 9 5.52 9 6.23V7\"></path><path d=\"M11 13c1.93 1.93 2.83 4.17 2 5-.83.83-3.07-.07-5-2-1.93-1.93-2.83-4.17-2-5 .83-.83 3.07.07 5 2Z\"></path>",
  "smile": "<circle cx=\"12\" cy=\"12\" r=\"10\"></circle><path d=\"M8 14s1.5 2 4 2 4-2 4-2\"></path><line x1=\"9\" x2=\"9.01\" y1=\"9\" y2=\"9\"></line><line x1=\"15\" x2=\"15.01\" y1=\"9\" y2=\"9\"></line>",
};

/** 取 emoji 对应的图标规格；未命中返回中性兜底。 */
function emojiSpec(glyph: string): EmojiSpec {
  return EMOJI_SPEC[glyph] ?? { ...EMOJI_FALLBACK, label: glyph || EMOJI_FALLBACK.label };
}

/**
 * 唯一的表情识别正则：匹配「默认以彩色呈现的 emoji」或「显式带 FE0F
 * 变体选择符的图形字符」。这既覆盖任意 emoji（不再是 6 个白名单），
 * 也排除 © ® ™ 这类同样是 Extended_Pictographic 但属于排版符号的字符。
 * ZWJ 组合按其中的图形字符逐个处理。
 */
const EMOJI_CHARS = '(?:\\p{Emoji_Presentation}|\\p{Extended_Pictographic}(?=\\uFE0F))';
const EMOJI_TEST_RE = new RegExp(EMOJI_CHARS, 'u');
// 捕获组提取图形字符；g 标志配合 .exec() 循环；[ \t]? 吞掉表情后一个空格/制表符
const EMOJI_SPLIT_RE = new RegExp(`(${EMOJI_CHARS})\\uFE0F?[ \\t]?`, 'gu');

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
        dataMdIcon: emojiSpec(match[1]).icon,
        dataMdTone: emojiSpec(match[1]).tone,
        dataMdLabel: emojiSpec(match[1]).label,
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
/** HTML 路径映射：从单一真源派生，不再维护第二份 emoji 表。 */
const EMOJI_HTML_ICONS: Record<string, { icon: string; tone: string; svg: string }> = Object.fromEntries(
  Object.entries(EMOJI_SPEC).map(([glyph, spec]) => [glyph, { icon: spec.icon, tone: spec.tone, svg: EMOJI_ICON_SVG[spec.icon] }]),
);
/** HTML 字符串路径的兜底：任意未命中 emoji 也渲染成中性图标。 */
const EMOJI_HTML_FALLBACK = { icon: EMOJI_FALLBACK.icon, tone: EMOJI_FALLBACK.tone, svg: EMOJI_ICON_SVG[EMOJI_FALLBACK.icon] };

const EMOJI_HTML_RE = new RegExp(`(${EMOJI_CHARS})\\uFE0F?[ \\t]?`, 'gu');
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
    const spec = EMOJI_HTML_ICONS[baseEmoji] ?? EMOJI_HTML_FALLBACK;
    const label = EMOJI_SPEC[baseEmoji]?.label ?? baseEmoji;
    result += `<span class="md-emoji" data-tone="${spec.tone}" role="img" aria-label="${label.replace(/"/g, '&quot;')}">${spec.svg}</span>`;
    cursor = emojiEnd;
  }
  if (cursor < html.length) result += html.slice(cursor);
  return result;
}

/** iframe 内联 CSS，与外层 .md-emoji 样式对齐 */
export const MD_EMOJI_IFRAME_CSS = `
.md-emoji{--md-emoji-color:#59636e;display:inline-flex;align-items:center;justify-content:center;width:1em;height:1em;margin-right:.25em;border-radius:.22em;background:color-mix(in srgb,var(--md-emoji-color) 16%,transparent);color:var(--md-emoji-color);vertical-align:-.12em;line-height:1}
.md-emoji>svg{width:1em;height:1em;display:block}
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
