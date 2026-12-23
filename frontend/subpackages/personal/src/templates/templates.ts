/**
 * 公众号样式模板 —— 12 套，字段见 `WritingTemplate`。
 *
 * `tokens` 决定配色，`structure` 决定结构件（编号标题 / 引用 / 文末分隔），
 * 渲染层只读这份数据，不感知任何模板 id 分支。
 */

import type { WritingTemplate } from '../types/writing'

const SANS = "-apple-system, BlinkMacSystemFont, 'PingFang SC', 'Microsoft YaHei UI', sans-serif"
const SERIF = "Georgia, 'Songti SC', 'SimSun', serif"

export const TEMPLATES: readonly WritingTemplate[] = [
  {
    id: 'classic',
    name: '经典蓝线',
    desc: '蓝色强调 + 编号标题 + 左线引用',
    category: '简约',
    appearance: 'light',
    font: { body: SANS, head: SANS },
    sizes: { h1: 22, h2: 18, h3: 16, body: 15, lh: 1.85, gap: 16 },
    tokens: { bg: '#FFFFFF', body: '#3F4654', title: '#101319', muted: '#8A909C', line: '#E6E9EF', accent: '#0057FF', soft: '#F2F6FF', tagBg: '#E3EDFF', codeBg: '#F5F6F8', codeFg: '#2B2F36', preBg: '#F5F6F8', preFg: '#2B2F36', tableHeadBg: '#F5F7FA', strong: '#101319' },
    structure: { numStyle: 'plain', quoteStyle: 'bar', endStyle: 'classic', h2Decor: 'bar' },
  },
  {
    id: 'minimal',
    name: '极简灰',
    desc: '中性灰阶 + 衬线标题 + 零装饰',
    category: '简约',
    appearance: 'light',
    font: { body: SANS, head: SERIF },
    sizes: { h1: 21, h2: 17, h3: 15.5, body: 15, lh: 1.9, gap: 18 },
    tokens: { bg: '#FAFAF8', body: '#333333', title: '#1A1A1A', muted: '#9A968C', line: '#E4E1D9', accent: '#1A1A1A', soft: '#F1F0EC', tagBg: '#EFEDE7', codeBg: '#F1F0EC', codeFg: '#333333', preBg: '#F1F0EC', preFg: '#333333', tableHeadBg: '#F1F0EC', strong: '#1A1A1A' },
    structure: { numStyle: 'none', quoteStyle: 'bar', endStyle: 'line', h2Decor: 'none' },
  },
  {
    id: 'mono',
    name: '黑白方框',
    desc: '黑白高对比 + 色带编号 + 深色代码块',
    category: '简约',
    appearance: 'light',
    font: { body: SANS, head: SANS },
    sizes: { h1: 22, h2: 18, h3: 16, body: 15, lh: 1.8, gap: 16 },
    tokens: { bg: '#FFFFFF', body: '#31302E', title: '#000000', muted: '#A39E98', line: '#E6E6E6', accent: '#191919', soft: '#F6F5F4', tagBg: '#F1EFEE', codeBg: '#F6F5F4', codeFg: '#191919', preBg: '#191919', preFg: '#E8E8E8', tableHeadBg: '#F6F5F4', strong: '#000000' },
    structure: { numStyle: 'chip', quoteStyle: 'bar', endStyle: 'square', h2Decor: 'none' },
  },
  {
    id: 'indigo',
    name: '深蓝紫标',
    desc: '靛蓝强调 + 色带编号 + 圆角引用卡',
    category: '商务',
    appearance: 'light',
    font: { body: SANS, head: SANS },
    sizes: { h1: 22, h2: 18, h3: 16, body: 15, lh: 1.8, gap: 18 },
    tokens: { bg: '#FFFFFF', body: '#425466', title: '#0A2540', muted: '#8898AA', line: '#E6EBF1', accent: '#635BFF', soft: '#F6F5FF', tagBg: '#E9E7FF', codeBg: '#E9E7FF', codeFg: '#0A2540', preBg: '#0A2540', preFg: '#D6E0F0', tableHeadBg: '#F6F5FF', strong: '#0A2540' },
    structure: { numStyle: 'chip', quoteStyle: 'card', endStyle: 'line', h2Decor: 'none' },
  },
  {
    id: 'green',
    name: '绿圆角标',
    desc: '青绿点缀 + 圆章编号 + 圆角引用卡',
    category: '活力',
    appearance: 'light',
    font: { body: SANS, head: SANS },
    sizes: { h1: 22, h2: 19, h3: 15, body: 15, lh: 1.8, gap: 22 },
    tokens: { bg: '#FFFFFF', body: '#374151', title: '#111827', muted: '#9CA3AF', line: '#E5E7EB', accent: '#05875F', soft: '#ECFDF5', tagBg: '#D1FAE5', codeBg: '#D1FAE5', codeFg: '#111827', preBg: '#18181B', preFg: '#D4D4D8', tableHeadBg: '#ECFDF5', strong: '#05875F' },
    structure: { numStyle: 'badge', quoteStyle: 'card', endStyle: 'dot', h2Decor: 'none' },
  },
  {
    id: 'coral',
    name: '珊瑚红标',
    desc: '珊瑚红强调 + 圆章编号 + 圆角引用卡',
    category: '活力',
    appearance: 'light',
    font: { body: SANS, head: SANS },
    sizes: { h1: 22, h2: 19, h3: 15.5, body: 15, lh: 1.8, gap: 20 },
    tokens: { bg: '#FFFFFF', body: '#484848', title: '#222222', muted: '#9CA3AF', line: '#EBEBEB', accent: '#DE3150', soft: '#FFF1F2', tagBg: '#FFE4E6', codeBg: '#FFE4E6', codeFg: '#222222', preBg: '#1F1F23', preFg: '#E4E4E7', tableHeadBg: '#FFF1F2', strong: '#DE3150' },
    structure: { numStyle: 'badge', quoteStyle: 'card', endStyle: 'dot', h2Decor: 'none' },
  },
  {
    id: 'rainbow',
    name: '彩色轮标',
    desc: '章节编号轮转五色 + 圆章编号',
    category: '活力',
    appearance: 'light',
    font: { body: SANS, head: SANS },
    sizes: { h1: 22, h2: 18.5, h3: 16, body: 15, lh: 1.8, gap: 18 },
    tokens: { bg: '#FFFFFF', body: '#374151', title: '#111827', muted: '#9CA3AF', line: '#E5E7EB', accent: '#9351E8', soft: '#F9FAFB', tagBg: '#F3F4F6', codeBg: '#F3F4F6', codeFg: '#111827', preBg: '#18181B', preFg: '#D4D4D8', tableHeadBg: '#F9FAFB', strong: '#111827' },
    structure: {
      numStyle: 'badge',
      quoteStyle: 'card',
      endStyle: 'dot',
      h2Decor: 'none',
      palette: ['#9351E8', '#05875F', '#DE3150', '#0066CC', '#AD6436'],
    },
  },
  {
    id: 'serif',
    name: '暖色衬线',
    desc: '暖纸底 + 衬线标题 + 下划线小节',
    category: '文艺',
    appearance: 'light',
    font: { body: SANS, head: SERIF },
    sizes: { h1: 23, h2: 19, h3: 16.5, body: 15.5, lh: 1.9, gap: 18 },
    tokens: { bg: '#FDFBF7', body: '#3D3D3A', title: '#141413', muted: '#8E8B82', line: '#E6DFD8', accent: '#AD6436', soft: '#F5F0E8', tagBg: '#EFE6D9', codeBg: '#F1EBE2', codeFg: '#3D3D3A', preBg: '#2A2622', preFg: '#E8E2D8', tableHeadBg: '#F5F0E8', strong: '#141413' },
    structure: { numStyle: 'plain', quoteStyle: 'warm', endStyle: 'classic', h2Decor: 'underline' },
  },
  {
    id: 'ink',
    name: '松墨',
    desc: '墨绿强调 + 宋体标题 + 水印大编号',
    category: '文艺',
    appearance: 'light',
    font: { body: SANS, head: SERIF },
    sizes: { h1: 22, h2: 18, h3: 16, body: 15, lh: 1.88, gap: 17 },
    tokens: { bg: '#F3F6F2', body: '#2A3A32', title: '#1F3A2E', muted: '#7C8F84', line: '#D5E0D6', accent: '#2F6B4F', soft: '#E7EEE7', tagBg: '#DCE8DD', codeBg: '#E7EEE7', codeFg: '#2A3A32', preBg: '#1F2A24', preFg: '#D8E2DA', tableHeadBg: '#E7EEE7', strong: '#1F3A2E' },
    structure: { numStyle: 'watermark', quoteStyle: 'bar', endStyle: 'classic', h2Decor: 'none' },
  },
  {
    id: 'editorial',
    name: '杂志编辑',
    desc: '绯红强调 + 重磅衬线 + 报刊大引语',
    category: '文艺',
    appearance: 'light',
    font: { body: SANS, head: SERIF },
    sizes: { h1: 26, h2: 21, h3: 17, body: 15.5, lh: 1.9, gap: 20 },
    tokens: { bg: '#FFFFFF', body: '#22211E', title: '#14120E', muted: '#8A8376', line: '#D9D3C8', accent: '#C43A2D', soft: '#FBF3F1', tagBg: '#FFE9A8', codeBg: '#F0ECE5', codeFg: '#C43A2D', preBg: '#F3EFE9', preFg: '#2A2722', tableHeadBg: '#14120E', tableHeadFg: '#F5F0E6', strong: '#C43A2D' },
    structure: { numStyle: 'plain', quoteStyle: 'big', endStyle: 'square', h2Decor: 'rule' },
  },
  {
    id: 'night',
    name: '深底绿光',
    desc: '深色底 + 荧光绿 + 水印大编号',
    category: '暗色',
    appearance: 'dark',
    font: { body: SANS, head: SANS },
    sizes: { h1: 22, h2: 19, h3: 15.5, body: 15, lh: 1.8, gap: 22 },
    tokens: { bg: '#191414', body: '#D7D5D3', title: '#FFFFFF', muted: '#8A8785', line: '#3A3634', accent: '#1DB954', soft: '#242020', tagBg: '#2E2A27', codeBg: '#2E2A27', codeFg: '#FFFFFF', preBg: '#100D0D', preFg: '#D4D4D8', tableHeadBg: '#242020', strong: '#1DB954' },
    structure: { numStyle: 'watermark', quoteStyle: 'bar', endStyle: 'line', h2Decor: 'none' },
  },
  {
    id: 'sakura',
    name: '夜樱',
    desc: '紫黑底 + 樱粉强调 + 衬线标题',
    category: '暗色',
    appearance: 'dark',
    font: { body: SANS, head: SERIF },
    sizes: { h1: 22, h2: 18.5, h3: 16, body: 15, lh: 1.85, gap: 18 },
    tokens: { bg: '#1A1420', body: '#D9D2E0', title: '#F7F2FA', muted: '#8E8399', line: '#332A3D', accent: '#F472B6', soft: '#241B2C', tagBg: '#2E2238', codeBg: '#2E2238', codeFg: '#F7F2FA', preBg: '#120E17', preFg: '#D9D2E0', tableHeadBg: '#241B2C', strong: '#F472B6' },
    structure: { numStyle: 'badge', quoteStyle: 'card', endStyle: 'dot', h2Decor: 'none' },
  },
]

/** 模板缩略卡与新建弹层的固定示例正文。 */
export const SAMPLE_MARKDOWN = '# 把一件事讲清楚\n\n## 先想清楚读者是谁\n\n> 删掉所有形容词还能成立，才算真的写完。'

/** 按 id 取模板；不在表内回落 `classic`。 */
export function tplOf(id: string): WritingTemplate {
  return TEMPLATES.find((t) => t.id === id) ?? TEMPLATES[0]
}
