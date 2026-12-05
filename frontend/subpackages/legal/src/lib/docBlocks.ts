/**
 * 语料正文的轻量 Markdown 解析。
 *
 * ## 为什么不用 marked / react-markdown
 *
 * 语料实测只用到了极少几种构造（抽样 4 万字符的典型案例）：
 *
 *     YAML front matter   1 段
 *     `# 标题`            1 处（多数条文体就一行）
 *     `一、` / `（一）`    151 处   ← 真正的小标题
 *     `1、`               49 处
 *     水平线 `---`        2 处
 *     `**粗体**`          0 处
 *     表格 / 代码块        0 处
 *
 * 引入完整 Markdown 渲染器会带来 XSS 面（dangerouslySetInnerHTML）和
 * 一堆语料里根本不存在的语法，得不偿失。这里只做「够用且安全」的解析：
 * 输出结构化数据，由 React 渲染成元素，不走 innerHTML。
 */

/** 一段正文的结构。kind 决定用哪个标签渲染。
 *
 * level 1 = 文档大标题（语料里的 `# xxx`，居中展示）
 * level 2 = 分节（`一、` `三十五、`，案例分节 / 法律章名）
 * level 3 = 条内分项（`（一）` `1、`）
 */
export type DocBlock =
  | { kind: 'heading'; level: 1 | 2 | 3; text: string }
  | { kind: 'paragraph'; text: string }

/** 二级：`一、` `三十五、`（案例分节、法律章名）。 */
const CN_H1 = /^[一二三四五六七八九十百千]+、/
/** 三级：`（一）` `(1)`、`1、`（条内分项）。 */
const CN_H2 = /^(?:[（(][一二三四五六七八九十百\d]+[）)]|\d+、)/

/**
 * 剥掉 YAML front matter。
 *
 * 实测案例文件开头是：
 *
 *     ---
 *     title: "…"
 *     issuer: "最高人民法院"
 *     released: "2015-12-04"
 *     source: "https://…"
 *     ---
 *
 * 这些是语料元数据，不是判决正文。原样渲染会以 `title: "…"` 出现在标题下，
 * 用户看到的第一屏全是字段名。只剥离**文件开头**的 `---` 块，正文中间的
 * `---`（水平分隔线）不受影响。
 */
export function stripFrontMatter(raw: string): string {
  const text = raw.replace(/^\uFEFF/, '')
  if (!text.startsWith('---')) return text
  const end = text.indexOf('\n---', 3)
  if (end === -1) return text
  return text.slice(end + 4).replace(/^\s*\n/, '')
}

/**
 * 把正文切成块。空行分段；单行 `---` 丢弃；标题行单独成块。
 */
export function parseDocBlocks(raw: string): DocBlock[] {
  const body = stripFrontMatter(raw)
  const blocks: DocBlock[] = []

  for (const chunk of body.split(/\n{2,}/)) {
    const text = chunk.trim()
    if (!text) continue
    // 水平分隔线：单独一行 `---` / `***` / `___`
    if (/^(?:-{3,}|\*{3,}|_{3,})$/.test(text)) continue

    // `# 一级` / `## 二级`：多数条文体就是「# 第二十二条」，标题已在页头，
    // 这里仍保留成标题块（阅读长文时它是真实的分节标志）。
    const md = /^(#{1,6})\s+(.*)$/.exec(text)
    if (md) {
      const level = md[1].length === 1 ? 1 : 2
      blocks.push({ kind: 'heading', level, text: md[2].trim() })
      continue
    }

    // 中文层级小标题。实测案例类「三十五、」是案件分节，
    // 「（一）基本案情」是条内分项，同级会让两级糊成一片。
    if (text.length <= 40 && !text.includes('\n')) {
      if (CN_H1.test(text)) {
        blocks.push({ kind: 'heading', level: 2, text })
        continue
      }
      if (CN_H2.test(text)) {
        blocks.push({ kind: 'heading', level: 3, text })
        continue
      }
    }

    blocks.push({ kind: 'paragraph', text })
  }

  return blocks
}
