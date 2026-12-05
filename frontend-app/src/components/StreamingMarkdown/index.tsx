import { MarkdownText } from '../MarkdownText'

/** 流式与终态共用同一整篇 AST，只额外延迟未完成富围栏。 */
export function StreamingMarkdown({ text }: { text: string }) {
  return <MarkdownText text={text} streaming />
}
