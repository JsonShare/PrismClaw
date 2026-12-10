import { unified, type PluggableList } from 'unified';
import { toHast } from 'mdast-util-to-hast';
import rehypeRaw from 'rehype-raw';
import rehypeKatex from 'rehype-katex';
import type { Root as MdastRoot } from 'mdast';
import type { Root as HastRoot } from 'hast';
import { rehypeEmojiIcons, rehypeSafeHtml, rehypeSemanticAlerts, rehypeTableLabels } from '../chat/markdown-utils';

function mathSourceBody(value: string, display: boolean): string {
  const delimiter = display ? '$$' : '$';
  const trimmed = value.trim();
  if (trimmed.length >= delimiter.length * 2 && trimmed.startsWith(delimiter) && trimmed.endsWith(delimiter)) {
    return trimmed.slice(delimiter.length, -delimiter.length);
  }
  return value;
}

export function mathSource(value: string, display: boolean): string {
  let body = mathSourceBody(value, display);
  if (display) {
    body = body.replace(/^\r?\n/, '').replace(/\r?\n$/, '');
    return `$$\n${body}\n$$`;
  }
  return `$${body}$`;
}

// rehype-katex 会直接消费 code.language-math，绕过 React 富围栏与流式 Pending。
// 在 rehypeRaw 前仅把 AST 产出的 math 围栏别名归一为 latex，两种围栏统一走 MathBlock；
// 不改代码文本，也不处理 rehypeRaw 之后用户 raw HTML 中伪造的 class。
function rehypeMathFenceToReact() {
  return (tree: any) => {
    const visit = (node: any) => {
      const code = node?.tagName === 'pre'
        ? node.children?.find((child: any) => child?.tagName === 'code')
        : null;
      const classes = code?.properties?.className;
      if (Array.isArray(classes) && classes.includes('language-math')) {
        code.properties.className = classes.map((name: string) => name === 'language-math' ? 'language-latex' : name);
      }
      node?.children?.forEach(visit);
    };
    visit(tree);
  };
}

// mdast-util-to-hast 会在块级容器之间插入纯换行 text 节点做源码格式化。
// HTML 默认会折叠这些空白，但聊天正文的 `white-space: pre-line` 会把它们显示出来，
// 于是「1. 标题」编号独占一行、嵌套列表被撑出巨大空隙。这里在渲染前剪掉它们；
// 作者真正写的软换行仍留在 p / li 的文本节点里，不受影响。
const STRUCTURAL_WHITESPACE_PARENTS = new Set(['ol', 'ul', 'li', 'blockquote']);
const WHITESPACE_ONLY = /^[\r\n\t ]+$/;

function stripStructuralWhitespace(tree: HastRoot): void {
  const visit = (node: any) => {
    if (!Array.isArray(node?.children)) return;
    if (node.type === 'element' && STRUCTURAL_WHITESPACE_PARENTS.has(node.tagName)) {
      node.children = node.children.filter(
        (child: any) => !(child?.type === 'text' && WHITESPACE_ONLY.test(child.value ?? '')),
      );
    }
    node.children.forEach(visit);
  };
  visit(tree);
}

export function markdownDocumentToHast(mdastRoot: MdastRoot, preRawPlugins: PluggableList = []): HastRoot {
  const tree = toHast(mdastRoot, { allowDangerousHtml: true }) as HastRoot;
  stripStructuralWhitespace(tree);
  return unified()
    .use(preRawPlugins)
    .use(rehypeRaw)
    .use(rehypeSafeHtml)
    .use(rehypeSemanticAlerts)
    .runSync(tree) as HastRoot;
}

export function markdownDocumentToDisplayHast(mdastRoot: MdastRoot): HastRoot {
  const tree = markdownDocumentToHast(mdastRoot, [rehypeMathFenceToReact]);
  return unified()
    .use(rehypeKatex)
    .use(rehypeEmojiIcons)
    .use(rehypeTableLabels)
    .runSync(tree) as HastRoot;
}
