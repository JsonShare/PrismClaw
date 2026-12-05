import { parseMarkdownDocument } from '../markdown-ast/index.js';
import { toHtml } from 'hast-util-to-html';
import { sanitizeHtmlString } from '../chat/html-sanitize';
import { markdownDocumentToHast, mathSource } from './markdown-hast';

function classNames(node: any): string[] {
  const value = node?.properties?.className;
  return Array.isArray(value) ? value.map(String) : String(value || '').split(/\s+/).filter(Boolean);
}

function hastText(node: any): string {
  if (!node) return '';
  if (node.type === 'text') return String(node.value ?? '');
  return Array.isArray(node.children) ? node.children.map(hastText).join('') : '';
}

function element(tagName: string, className: string, children: any[]) {
  return { type: 'element', tagName, properties: { className: [className] }, children };
}

function mathSourceForNode(node: any, display: boolean, source: string): string {
  const value = hastText(node);
  const matchesValue = (body: string) => body === value || (
    !/[\r\n]/.test(body) && !/[\r\n]/.test(value) && body.trim() === value.trim()
  );
  const start = node?.position?.start?.offset;
  const end = node?.position?.end?.offset;
  if (Number.isInteger(start) && Number.isInteger(end)) {
    const original = source.slice(start, end);
    if (original.startsWith('$$') && original.endsWith('$$') && matchesValue(original.slice(2, -2))) {
      return original;
    }
    const delimiter = display ? '$$' : '$';
    if (original.startsWith(delimiter) && original.endsWith(delimiter)) {
      let body = original.slice(delimiter.length, -delimiter.length);
      if (display) body = body.replace(/^\r?\n/, '').replace(/\r?\n$/, '');
      // 顶层公式可逐字保留源定界符、单行边界空白与换行；容器内偏移切片带
      // >、列表标记或缩进时，不修补源字符串，改用 mdast 语义值重建公式。
      if (matchesValue(body)) return original;
    }
  }
  return mathSource(value, display);
}

function rehypeExportStructure(source: string) {
  return (tree: any) => {
    const visit = (node: any, parent: any = null, index = -1) => {
      if (node?.type === 'element' && parent) {
        const classes = classNames(node);
        if ((node.tagName === 'code' || node.tagName === 'span') && classes.includes('math-inline')) {
          parent.children[index] = { type: 'text', value: mathSourceForNode(node, false, source) };
          return;
        }
        if (node.tagName === 'div' && classes.includes('math-display')) {
          parent.children[index] = element('p', 'math-source', [
            { type: 'text', value: mathSourceForNode(node, true, source) },
          ]);
          return;
        }
        if (node.tagName === 'pre') {
          const code = node.children?.find((child: any) => child?.type === 'element' && child.tagName === 'code');
          if (code) {
            const codeClasses = classNames(code);
            if (codeClasses.includes('math-display')) {
              parent.children[index] = element('p', 'math-source', [
                { type: 'text', value: mathSourceForNode(node, true, source) },
              ]);
              return;
            }
            const languageClass = codeClasses.find((name) => name.startsWith('language-'));
            const language = languageClass ? languageClass.slice('language-'.length).toLowerCase() : '';
            if (language === 'math' || language === 'latex') {
              const codeText = hastText(code).replace(/\n$/, '');
              parent.children[index] = element('p', 'math-source', [
                { type: 'text', value: mathSource(codeText, true) },
              ]);
              return;
            }
            if (!codeClasses.includes('math-inline')) {
              const label = language && language !== 'text' ? language : 'code';
              const lastChild = code.children?.[code.children.length - 1];
              if (lastChild?.type === 'text') lastChild.value = lastChild.value.replace(/\n$/, '');
              parent.children[index] = element('div', 'code-block', [
                element('div', 'code-block-header', [
                  { type: 'element', tagName: 'span', properties: {}, children: [{ type: 'text', value: label }] },
                ]),
                element('div', 'code-block-body', [node]),
              ]);
              return;
            }
          }
        }
      }
      for (let childIndex = 0; childIndex < (node?.children?.length || 0); childIndex += 1) {
        visit(node.children[childIndex], node, childIndex);
      }
    };
    visit(tree);
  };
}

export function renderMarkdownToHtml(src: string): string {
  if (!src || typeof src !== 'string') return '';
  const document = parseMarkdownDocument(src);
  const tree = markdownDocumentToHast(document, [[rehypeExportStructure, src]]);
  return sanitizeHtmlString(toHtml(tree));
}
