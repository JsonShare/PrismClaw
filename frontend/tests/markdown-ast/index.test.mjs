import test from 'node:test';
import assert from 'node:assert/strict';
import {
  unclosedMarkdownFenceOffset,
  parseMarkdownDocument,
} from '../../src/lib/markdown-ast/index.js';

function nodesOfType(node, type, found = []) {
  if (node?.type === type) found.push(node);
  for (const child of node?.children || []) nodesOfType(child, type, found);
  return found;
}

test('parseMarkdownDocument follows CommonMark without repairing unmatched markers', () => {
  for (const source of ['**结论：**中文', '**英文：**ABC', '__加粗__中文', '未闭合**']) {
    const tree = parseMarkdownDocument(source);
    assert.equal(nodesOfType(tree, 'strong').length, 0);
    assert.equal(nodesOfType(tree, 'text').map((node) => node.value).join(''), source);
  }
});

test('parseMarkdownDocument preserves escaped CJK markers literally', () => {
  for (const [source, expected] of [
    ['\\*\\*结论：\\*\\*中文', '**结论：**中文'],
    ['\\_\\_加粗\\_\\_中文', '__加粗__中文'],
  ]) {
    const tree = parseMarkdownDocument(source);
    assert.equal(nodesOfType(tree, 'strong').length, 0);
    assert.equal(nodesOfType(tree, 'text').map((node) => node.value).join(''), expected);
  }
});

test('parseMarkdownDocument preserves references and their destinations', () => {
  const source = '[**标签：**中文][ref]\n\n[ref]: https://example.com/a**b "标题"';
  const tree = parseMarkdownDocument(source);
  const reference = nodesOfType(tree, 'linkReference')[0];
  const definition = nodesOfType(tree, 'definition')[0];
  assert.equal(reference.identifier, 'ref');
  assert.equal(nodesOfType(reference, 'strong').length, 0);
  assert.equal(definition.url, 'https://example.com/a**b');
  assert.equal(definition.title, '标题');
});

test('parseMarkdownDocument supports math and standard GFM tables', () => {
  const tree = parseMarkdownDocument('inline $x^2$\n\n$$\ny=1\n$$\n\n| A | B |\n|---|---|\n| 1 | 2 |');
  assert.equal(nodesOfType(tree, 'inlineMath')[0].value, 'x^2');
  assert.equal(nodesOfType(tree, 'math')[0].value, 'y=1');
  assert.equal(nodesOfType(tree, 'table').length, 1);
});

test('parseMarkdownDocument follows remarkMath currency-like dollar parsing', () => {
  const tree = parseMarkdownDocument('$100 和 $200');
  assert.deepEqual(
    tree.children[0].children.map(({ type, value }) => ({ type, value })),
    [
      { type: 'inlineMath', value: '100 和 ' },
      { type: 'text', value: '200' },
    ],
  );
});

test('malformed tables degrade to paragraphs without source rewriting', () => {
  const source = '| A | B |\n|---|---|---|\n| 1 | 2 |';
  const tree = parseMarkdownDocument(source);
  assert.equal(tree.children.length, 1);
  assert.equal(tree.children[0].type, 'paragraph');
  assert.equal(nodesOfType(tree, 'table').length, 0);
  assert.equal(nodesOfType(tree, 'text').map((node) => node.value).join(''), source);
});

test('pipe tables inside fenced and indented code remain byte-equivalent code text', () => {
  const source = '```md\n| A | B |\n|---|---|---|\n| 1 | 2 |\n```';
  const fenced = parseMarkdownDocument(source).children[0];
  assert.equal(fenced.type, 'code');
  assert.equal(fenced.value, '| A | B |\n|---|---|---|\n| 1 | 2 |');

  const indented = parseMarkdownDocument('    | A | B |\n    |---|---|\n    | 1 | 2 |').children[0];
  assert.equal(indented.type, 'code');
  assert.equal(indented.value, '| A | B |\n|---|---|\n| 1 | 2 |');
});

test('first-line indentation is consumed as code, never trimmed into a paragraph', () => {
  const tree = parseMarkdownDocument('    const x = 1;\n    return x;');
  assert.equal(tree.children[0].type, 'code');
  assert.equal(tree.children[0].value, 'const x = 1;\nreturn x;');
});

test('tail fence locator enforces indentation, marker, length, info and closing rules', () => {
  for (const [source, unclosed] of [
    ['```js\ncode\n```', false],
    ['```js\ncode\n```not-close', true],
    ['````js\ncode\n```', true],
    ['```js\ncode\n```` \t', false],
    ['```js\ncode\n~~~', true],
    ['```js\ncode\n    ```', true],
    ['    ```js\ncode', false],
    ['```bad`info\ncode', false],
    ['~~~js\ncode\n~~~~', false],
  ]) {
    assert.equal(unclosedMarkdownFenceOffset(source), unclosed ? source.length : null, source);
  }
});

test('tail fence locator follows fenced code inside CommonMark containers', () => {
  for (const source of [
    '> ```mermaid\n> graph TD; A-->B',
    '- ```mermaid\n  graph TD; A-->B',
    '> - ~~~js\n>   const x = 1;',
  ]) {
    assert.equal(unclosedMarkdownFenceOffset(source), source.length, source);
  }
  for (const source of [
    '> ```mermaid\n> graph TD; A-->B\n> ```',
    '- ```mermaid\n  graph TD; A-->B\n  ```',
    '> - ~~~js\n>   const x = 1;\n>   ~~~',
  ]) {
    assert.equal(unclosedMarkdownFenceOffset(source), null, source);
  }
});

test('tail fence locator returns the mdast-compatible offset before container line endings', () => {
  for (const [source, offset] of [
    ['> ```mermaid\n> graph\n', 20],
    ['> ```mermaid\r\n> graph\r\n', 21],
    ['> - ```mermaid\n>   graph\n', 24],
    ['- ```latex\n  x^2\n  ', 17],
    ['> ```latex\n> x^2\n>', 17],
    ['- ```latex\n  x^2\n\n', 18],
  ]) {
    assert.equal(unclosedMarkdownFenceOffset(source), offset, JSON.stringify(source));
    const code = nodesOfType(parseMarkdownDocument(source), 'code')[0];
    assert.equal(code.position.end.offset, offset, JSON.stringify(source));
  }
});

test('tail fence locator ignores unclosed fences implicitly ended before later content', () => {
  for (const source of [
    '> ```js\n> old\n\n```mermaid\ngraph TD; A-->B\n```',
    '- ```js\n  old\n\n```mermaid\ngraph TD; A-->B\n```',
    '> ```js\n> old\n\nafter',
    '> ```js\n> old\n\n',
  ]) {
    assert.equal(unclosedMarkdownFenceOffset(source), null, source);
  }
});

test('tail fence locator handles CRLF without treating pseudo-closing lines as boundaries', () => {
  const source = '```js\r\nconst x = 1;\r\n```not-close\r\nstill code\r\n```   \r\n\r\nafter';
  assert.equal(unclosedMarkdownFenceOffset(source), null);
});
