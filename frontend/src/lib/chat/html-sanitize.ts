/**
 * 内联 HTML 白名单 —— 显示路径（rehypeSafeHtml）与导出路径（sanitizeHtmlString）共用。
 *
 * 模型输出一律视为不可信内容：只放行排版类标签，属性仅保留 class/title/href
 * 以及受限的 color；script/style/iframe/img 等直接丢弃，其余未知标签解包保文字。
 * 白名单与属性消毒规则只在本文件定义一份，两条路径各自只做所在数据形态的树遍历。
 */

// 必须包含所有「Markdown 语法会生成的结构标签」：白名单里没有的标签会被解包成纯文本，
// 导致表格/列表/引用/标题这些由 markdown 本身产生的元素一并失去语义。
const SAFE_HTML_TAGS = new Set([
  'a', 'abbr', 'b', 'br', 'cite', 'code', 'del', 'details', 'div', 'em', 'hr', 'i',
  'ins', 'kbd', 'mark', 'p', 'q', 's', 'small', 'span', 'strong', 'sub', 'summary', 'sup', 'u',
  // 结构标签（由 markdown 生成，不是模型手写 HTML）
  'blockquote', 'h1', 'h2', 'h3', 'h4', 'h5', 'h6', 'ul', 'ol', 'li', 'pre',
  'table', 'thead', 'tbody', 'tfoot', 'tr', 'td', 'th', 'caption', 'figure', 'figcaption',
]);
const DROP_HTML_TAGS = new Set([
  'script', 'style', 'iframe', 'object', 'embed', 'link', 'meta', 'base', 'form',
  'button', 'textarea', 'select', 'option', 'svg', 'math', 'video', 'audio', 'canvas',
  'template', 'noscript', 'img', 'picture', 'source', 'frame', 'frameset',
]);
const HTML_COLOR_RE = /^(#[0-9a-f]{3,8}|rgba?\(\s*\d{1,3}\s*,\s*\d{1,3}\s*,\s*\d{1,3}\s*(?:,\s*(?:0|1|0?\.\d+)\s*)?\)|[a-z]{3,20})$/i;
const HTML_CLASS_RE = /^[a-z0-9_-]{1,40}$/i;
const HTML_HREF_RE = /^(https?:|mailto:)/i;
const HTML_STYLE_PROPS = new Set(['color', 'background-color']);

export function sanitizeHtmlColor(value: unknown): string {
  const color = typeof value === 'string' ? value.trim() : '';
  return color && HTML_COLOR_RE.test(color) ? color : '';
}

function sanitizeHtmlStyle(value: unknown): string {
  if (typeof value !== 'string') return '';
  const kept: string[] = [];
  for (const declaration of value.split(';')) {
    const index = declaration.indexOf(':');
    if (index < 0) continue;
    const prop = declaration.slice(0, index).trim().toLowerCase();
    const val = declaration.slice(index + 1).trim().toLowerCase();
    if (!HTML_STYLE_PROPS.has(prop)) continue;
    if (!HTML_COLOR_RE.test(val)) continue;
    kept.push(`${prop}: ${val}`);
  }
  return kept.join('; ');
}

export function sanitizeHtmlProperties(raw: any): Record<string, unknown> {
  const props = raw || {};
  const out: Record<string, unknown> = {};
  const classes = (Array.isArray(props.className) ? props.className : String(props.className || '').split(/\s+/))
    .map((item: unknown) => String(item))
    .filter((item: string) => HTML_CLASS_RE.test(item))
    .slice(0, 4);
  if (classes.length) out.className = classes;
  if (typeof props.title === 'string' && props.title.length <= 200) out.title = props.title;
  const href = typeof props.href === 'string' ? props.href.trim() : '';
  if (href && HTML_HREF_RE.test(href)) out.href = href;
  const style = sanitizeHtmlStyle(props.style);
  const color = sanitizeHtmlColor(props.color);
  const merged = [style, color ? `color: ${color}` : ''].filter(Boolean).join('; ');
  if (merged) out.style = merged;
  // GFM 表格对齐、有序列表起始序号都是语法自带的属性，不能一并剥掉
  if (typeof props.start === 'number' && props.start >= 0) out.start = Math.min(9999, props.start);
  if (typeof props.align === 'string' && /^(left|center|right)$/.test(props.align)) out.align = props.align;
  return out;
}

/** 标签消毒动作：显示路径与导出路径共用同一判定，杜绝白名单出现两份。 */
type HtmlTagAction = 'drop' | 'font' | 'unwrap' | 'checkbox' | 'keep';

export function classifyHtmlTag(tag: string, rawProps?: any): HtmlTagAction {
  if (DROP_HTML_TAGS.has(tag)) return 'drop';
  // <font color="red"> → <span style="color: red">
  if (tag === 'font') return 'font';
  if (!SAFE_HTML_TAGS.has(tag)) {
    // GFM 任务列表的勾选框：只放行 checkbox，其余表单控件一律丢弃
    if (tag === 'input') {
      return String(rawProps?.type || '').toLowerCase() === 'checkbox' ? 'checkbox' : 'drop';
    }
    return 'unwrap';
  }
  return 'keep';
}

/**
 * 字符串级消毒：把统一 AST 管线序列化出的 HTML 按显示路径的白名单过滤后回写。
 * 供导出路径（同源隐藏 iframe）使用——导出先经过 rehype 结构与安全插件，
 * 序列化后再用本函数保证 DOM 回写仍遵守同一套规则。
 */
export function sanitizeHtmlString(raw: string): string {
  if (!raw || typeof raw !== 'string') return '';
  const doc = new DOMParser().parseFromString(raw, 'text/html');

  const readProps = (el: Element): Record<string, unknown> => {
    const out: Record<string, unknown> = {};
    for (const attr of Array.from(el.attributes)) {
      const name = attr.name.toLowerCase();
      if (name === 'class') out.className = attr.value;
      else out[name] = attr.value;
    }
    // checked 是布尔属性：存在即真（对应 rehype 里 properties.checked === true）
    if (Object.prototype.hasOwnProperty.call(out, 'checked')) out.checked = true;
    return out;
  };
  const clearAttributes = (el: Element) => {
    while (el.attributes.length) el.removeAttribute(el.attributes[0].name);
  };
  const applyProps = (el: Element, props: Record<string, unknown>) => {
    for (const [key, value] of Object.entries(props)) {
      if (value == null) continue;
      if (key === 'className') {
        const classes = value as string[];
        if (classes.length) el.setAttribute('class', classes.join(' '));
      } else if (key === 'checked' || key === 'disabled') {
        if (value) el.setAttribute(key, '');
      } else if (typeof value === 'number') {
        el.setAttribute(key, String(value));
      } else if (typeof value === 'string') {
        el.setAttribute(key, value);
      }
    }
  };

  const sanitizeChildren = (parent: Node) => {
    const next: Node[] = [];
    for (const child of Array.from(parent.childNodes)) {
      // 文本/注释等非元素节点保留（与 rehypeSafeHtml 对 text 的处理一致）
      if (child.nodeType !== 1 /* ELEMENT_NODE */) {
        next.push(child);
        continue;
      }
      const el = child as Element;
      const tag = el.tagName.toLowerCase();
      const rawProps = readProps(el);
      const action = classifyHtmlTag(tag, rawProps);
      if (action === 'drop') continue;
      if (action === 'font') {
        const color = sanitizeHtmlColor(el.getAttribute('color'));
        const span = doc.createElement('span');
        if (color) span.setAttribute('style', `color: ${color}`);
        while (el.firstChild) span.appendChild(el.firstChild);
        sanitizeChildren(span);
        next.push(span);
        continue;
      }
      if (action === 'unwrap') {
        sanitizeChildren(el);
        while (el.firstChild) next.push(el.removeChild(el.firstChild));
        continue;
      }
      if (action === 'checkbox') {
        clearAttributes(el);
        el.setAttribute('type', 'checkbox');
        el.setAttribute('disabled', '');
        if (rawProps.checked) el.setAttribute('checked', '');
        next.push(el);
        continue;
      }
      const clean = sanitizeHtmlProperties(rawProps);
      clearAttributes(el);
      applyProps(el, clean);
      sanitizeChildren(el);
      next.push(el);
    }
    while (parent.firstChild) parent.removeChild(parent.firstChild);
    for (const node of next) parent.appendChild(node);
  };

  sanitizeChildren(doc.body);
  return doc.body.innerHTML;
}
