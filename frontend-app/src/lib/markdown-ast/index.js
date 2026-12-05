import { parse as parseMicromark, postprocess, preprocess } from 'micromark';
import { unified } from 'unified';
import remarkParse from 'remark-parse';
import remarkGfm from 'remark-gfm';
import remarkMath from 'remark-math';

const parser = unified()
  .use(remarkParse)
  .use(remarkGfm, { singleTilde: false })
  .use(remarkMath)
  .freeze();

export function parseMarkdownDocument(source) {
  return parser.runSync(parser.parse(source));
}

const STREAMING_FENCE_SUFFIX_TOKENS = new Set([
  'lineEnding',
  'blockQuotePrefix',
  'blockQuoteMarker',
  'blockQuotePrefixWhitespace',
  'listItemIndent',
]);

export function unclosedMarkdownFenceOffset(content) {
  const source = String(content ?? '');
  const document = parseMicromark().document();
  const events = postprocess(document.write(preprocess()(source, undefined, true)));
  let fenceCount = 0;
  let candidate = null;
  for (let index = 0; index < events.length; index += 1) {
    const [event, token] = events[index];
    if (event === 'enter' && token.type === 'codeFenced') fenceCount = 0;
    if (event === 'exit' && token.type === 'codeFencedFence') fenceCount += 1;
    if (event === 'exit' && token.type === 'codeFenced') {
      candidate = fenceCount === 1 ? { index, offset: token.end.offset } : null;
    }
  }
  if (!candidate) return null;
  for (let index = candidate.index + 1; index < events.length; index += 1) {
    const [event, token] = events[index];
    if (event === 'enter' && !STREAMING_FENCE_SUFFIX_TOKENS.has(token.type)) return null;
  }
  return candidate.offset;
}
