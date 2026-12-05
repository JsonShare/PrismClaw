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

export function markdownDocumentToHast(mdastRoot: MdastRoot, preRawPlugins: PluggableList = []): HastRoot {
  const tree = toHast(mdastRoot, { allowDangerousHtml: true }) as HastRoot;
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
