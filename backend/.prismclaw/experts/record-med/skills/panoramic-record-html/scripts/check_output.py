#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""全景病历 HTML 交付校验。

用法:
    python3 scripts/check_output.py <输出.html>
    python3 scripts/check_output.py assets/panoramic-record-template.html --skip-demo
    python3 scripts/check_output.py <输出.html> --allow "<确属原文的真实值>"
    # --allow 仅用于真实资料恰好撞上演示指纹的个别值，必须逐项核对；
    # 演示指纹成片命中说明数据没换，应回到 SKILL 第 0 步，不要放行交付。

退出码: 0 = 无 FAIL（可能有 WARN）; 1 = 存在 FAIL。

脚本只查可机械判定的部分：结构钩子是否齐全、是否有外部依赖、字号是否越界、
是否混入渐变/投影/动画、筛选计数是否与行数一致、趋势数据是否成型，
以及演示病例是否残留。事实准确性、医学口径、视觉质量仍靠
references/checklist.md 人工核对。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

# --- 结构钩子：样式与脚本都挂在这些 id 上，缺一个交互就会静默失效 ---------
REQUIRED_IDS = [
    "main",
    "view-overview",
    "view-timeline",
    "view-trend",
    "tab-overview",
    "tab-timeline",
    "tab-trend",
    "tlFilter",
    "tlCount",
    "toast",
]

OPTIONAL_IDS = [
    "mdtDialog",
    "csvBtn",
    "chartGrid",
    "copyRead",
]

# --- 演示病例指纹：身份、诊断、特征数值出现即为“没换数据就交付” ----------
DEMO_FAIL = [
    "李国栋",
    "湖南省肿瘤医院",
    "胸部肿瘤内科",
    "右肺下叶鳞状细胞癌",
    "肺下叶鳞癌",
    "肺鳞癌",
    "cT4N3M1c",
    "42.43",
    "34.48",
    "60×49",
]

# 演示日期与派生数值：可能是巧合，只提示
DEMO_WARN = [
    "08-31",
    "09-05",
    "09-13",
    "09-24",
    "10-04",
    "Ki-67 &gt;50%",
    "PD-L1 65%",
]


FONT_MIN, FONT_MAX = 13.0, 20.0

DECORATION_RULES = [
    (r"(?:linear|radial|conic)-gradient", "渐变"),
    (r"@keyframes", "关键帧动画"),
    (r"\banimation\s*:\s*(?!none)", "animation"),
    (r"text-shadow", "文字投影"),
    (r"filter\s*:\s*(?:blur|drop-shadow)", "模糊/投影滤镜"),
]

failures: list[str] = []
warnings: list[str] = []
notes: list[str] = []


def fail(msg: str) -> None:
    failures.append(msg)


def warn(msg: str) -> None:
    warnings.append(msg)


def info(msg: str) -> None:
    notes.append(msg)


def strip_comments(text: str) -> str:
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    return re.sub(r"<!--.*?-->", "", text, flags=re.S)


def slice_block(text: str, marker: str) -> str:
    start = text.find(marker)
    if start < 0:
        return ""
    end = text.find("</div>", start)
    return text[start:end] if end > 0 else text[start:]


def view_block(html: str, view_id: str) -> str:
    """截取单个 <section class="view" id="view-*"> 的内容。

    概览页里也有一份时间轴预览（同样用 .tl-row），不按视图切片会把预览行
    算进时间轴总数，计数核对全错。
    """
    start = html.find(f'id="{view_id}"')
    if start < 0:
        return ""
    nxt = re.search(r'<section[^>]*class="[^"]*\bview\b', html[start + 1:])
    end = start + 1 + nxt.start() if nxt else len(html)
    return html[start:end]


def parse_chips(html: str, marker: str) -> list[tuple[str, int]]:
    block = slice_block(html, marker)
    return [
        (m.group(1), int(m.group(2)))
        for m in re.finditer(r'data-t="([^"]+)"[^>]*>[^<]*<span class="c">\((\d+)\)</span>', block)
    ]


def count_rows(html: str, pattern: str) -> int:
    return len(re.findall(pattern, html))


def check_basics(html: str) -> None:
    head = html[:4000].lower()
    if "<!doctype html" not in head:
        fail("缺少 <!DOCTYPE html>")
    if 'lang="zh-CN"' not in html[:2000]:
        fail('<html> 未声明 lang="zh-CN"')
    if not re.search(r'<meta[^>]+charset=["\']?utf-8', html[:4000], re.I):
        fail("缺少 utf-8 charset 声明")
    m = re.search(r"<title>(.*?)</title>", html, re.S)
    title = (m.group(1).strip() if m else "")
    if not title:
        fail("缺少 <title>")
    elif "全景病历" not in title:
        warn(f"<title> 未包含「全景病历」：{title}")
    for tag in ("<style", "<script"):
        if tag not in html:
            fail(f"缺少 {tag}> 块，页面不自包含")


def check_ids(html: str) -> None:
    present = set(re.findall(r'id="([^"]+)"', html))
    missing = [i for i in REQUIRED_IDS if i not in present]
    if missing:
        fail("缺少必需结构 id：" + "、".join(missing))
    absent_optional = [i for i in OPTIONAL_IDS if i not in present]
    if absent_optional:
        info("未使用的可选 id（无妨）：" + "、".join(absent_optional))


def check_external(html: str) -> None:
    hits = re.findall(
        r'<(?:script|img|iframe|source|link)\b[^>]*\b(?:src|href)\s*=\s*["\']'
        r'(?!#|data:|javascript:)([^"\']+)["\']',
        html,
    )
    if hits:
        fail("存在外部资源引用：" + "、".join(sorted(set(hits))[:6]))
    if re.search(r"@import", html):
        fail("存在 CSS @import，页面不再自包含")
    if re.search(r"url\(\s*['\"]?https?://", html, re.I):
        fail("存在远程 url() 资源引用")
    if re.search(r'<link\b[^>]*rel=["\']stylesheet', html, re.I):
        fail("存在外部样式表 <link rel=stylesheet>")


def check_fonts(html: str) -> None:
    literals = []
    for m in re.finditer(r"font-size\s*:\s*(\d+(?:\.\d+)?)px", html):
        value = float(m.group(1))
        literals.append(value)
        if not FONT_MIN <= value <= FONT_MAX:
            fail(f"字号越界：font-size:{m.group(1)}px（允许 {FONT_MIN:g}–{FONT_MAX:g}）")
    if literals and not any(not FONT_MIN <= v <= FONT_MAX for v in literals):
        warn(f"存在 {len(literals)} 处写死 px 字号，应改用 var(--fs-*)：{sorted(set(literals))}")
    tokens = set(re.findall(r"--fs-[a-z-]+", html))
    expected = {"--fs-meta", "--fs-body", "--fs-sub", "--fs-title", "--fs-data", "--fs-page", "--fs-hero"}
    if not expected.issubset(tokens):
        fail("字阶令牌不完整，缺少：" + "、".join(sorted(expected - tokens)))


def check_decorations(html: str) -> None:
    for pattern, label in DECORATION_RULES:
        if re.search(pattern, html, re.I):
            fail(f"出现禁用装饰：{label}")
    for m in re.finditer(r"box-shadow\s*:\s*([^;}\"']+)", html):
        if m.group(1).strip().lower() not in {"none", "0", "0 0"}:
            fail(f"出现禁用投影：box-shadow:{m.group(1).strip()[:40]}")
            break
    if re.search(r'<svg\b[^>]*preserveAspectRatio\s*=\s*["\']none', html, re.I):
        fail('图表使用了 preserveAspectRatio="none"，线宽会被拉伸')


def check_demo(html: str, allow: set[str]) -> None:
    hits = [t for t in DEMO_FAIL if t in html and t not in allow]
    if hits:
        fail("残留演示病例数据：" + "、".join(hits))
    soft = [t for t in DEMO_WARN if t in html and t not in allow]
    if soft:
        warn("疑似演示日期/数值：" + "、".join(soft) + "（真实数据撞上可 --allow 放行）")


def check_counts(html: str) -> None:
    tl_scope = view_block(html, "view-timeline")
    tl_chips = parse_chips(html, 'id="tlFilter"')
    tl_rows = count_rows(tl_scope, r'class="tl-row')
    tl_types = re.findall(r'class="tl-row[^"]*"\s+data-t="([^"]+)"', tl_scope)

    if not tl_chips:
        warn("时间轴筛选片未解析到计数，跳过计数核对")
    else:
        total_chip = next((n for t, n in tl_chips if t == "all"), None)
        if total_chip is not None and total_chip != tl_rows:
            fail(f"时间轴「全部」计数 {total_chip} 与实际行数 {tl_rows} 不符")
        for t, n in tl_chips:
            if t == "all":
                continue
            actual = tl_types.count(t)
            if n != actual:
                fail(f"时间轴筛选「{t}」计数 {n} 与实际 {actual} 条不符")
        bad_types = sorted({t for t in tl_types if t not in {c for c, _ in tl_chips}})
        if bad_types:
            fail("时间轴行 data-t 不在筛选类型内：" + "、".join(bad_types))

    m = re.search(r'id="tlCount"[^>]*>([^<]*)<', html)
    if m:
        n = re.search(r"(\d+)", m.group(1))
        if n and int(n.group(1)) != tl_rows:
            warn(f"时间轴的「当前显示 N 条」写的是 {n.group(1)}，实际 {tl_rows} 条")


def check_series(html: str, allow_empty: bool = False) -> None:
    start = html.find("var SERIES")
    if start < 0:
        fail("未找到趋势数据 SERIES 数组")
        return
    end = html.find("];", start)
    body = html[start:end if end > 0 else len(html)]
    entries = re.findall(r"\{\s*t[:']", body)
    if not entries or (allow_empty and "待确认" in body):
        if allow_empty:
            info("SERIES 为空或只有占位项——空白骨架模板的预期状态")
        else:
            fail("SERIES 数组为空，指标趋势视图会空白")
        return
    if len(entries) == 1 and re.search(
        r"t:\s*['\"]暂无可绘制趋势['\"][\s\S]*?pts:\s*\[\s*\]", body
    ):
        info("没有可绘制趋势，页面使用明确的空序列占位")
        return
    pts_blocks = re.findall(r"pts:\s*\[((?:\[[^\]]*\],?\s*)+)\]", body)
    if len(pts_blocks) != len(entries):
        warn(f"SERIES 有 {len(entries)} 项，但只有 {len(pts_blocks)} 项解析到 pts 数据")
    for i, block in enumerate(pts_blocks):
        pairs = len(re.findall(r"\[[^\]]*\]", block))
        if pairs < 2:
            warn(f"SERIES 第 {i + 1} 项只有 {pairs} 个时间点，已从趋势图剔除（模板会在图下注明）")
    if body.count("ref:") < len(entries):
        warn("SERIES 有指标缺 ref 参考区间，带宽会缺失")


def _valid_series_count(series_body: str) -> int:
    """真正可绘图的序列数：每项至少 2 个数值点；空占位序列（pts:[]）不计。"""
    count = 0
    for entry in re.split(r"(?=\{\s*t[:'])", series_body)[1:]:
        pairs = re.findall(
            r"\[\s*['\"][^'\"]*['\"]\s*,\s*-?\d+(?:\.\d+)?\s*\]", entry
        )
        if len(pairs) >= 2:
            count += 1
    return count


def check_tab_counts(html: str, allow_empty_trend: bool = False) -> None:
    """导航 Tab 上的条数也是演示数据，最容易被漏改。"""
    tab_c = {m.group(1): int(m.group(2)) for m in re.finditer(
        r'class="tab"[^>]*data-view="(timeline|trend)"[^>]*>[^<]*<span class="c">\(?(\d+)\)?</span>', html)}
    if not tab_c:
        return
    actual = {
        "timeline": count_rows(view_block(html, "view-timeline"), r'class="tl-row'),
    }
    start = html.find("var SERIES")
    series_body = html[start:html.find("];", start)] if start >= 0 else ""
    actual["trend"] = _valid_series_count(series_body)
    labels = {"timeline": "全病程时间轴", "trend": "指标趋势"}
    for key, shown in tab_c.items():
        if key == "trend":
            # 空白骨架（--blank）允许保留占位徽标；交付页 0 条也必须一致，
            # 空序列占位条目不得让 Tab 显示 1。
            if allow_empty_trend and actual["trend"] == 0:
                continue
            if shown != actual["trend"]:
                fail(
                    f"导航 Tab「{labels[key]}」计数 {shown} 与有效趋势序列 "
                    f"{actual['trend']} 不符（不足 2 点的占位序列不计入）"
                )
        elif actual[key] and shown != actual[key]:
            fail(f"导航 Tab「{labels[key]}」计数 {shown} 与实际 {actual[key]} 不符")


def check_chart_script(html: str) -> None:
    # 旧版横轴标签固定取下标 [0, 2, lastIdx]：序列恰好 2 点时 s.pts[2] 为
    # undefined，绘图末尾抛 TypeError，SVG 挂不上画布（checker 不执行 JS，
    # 只能用模式守卫防止回归）。
    if re.search(r"\[\s*0\s*,\s*2\s*,\s*lastIdx\s*\]\.forEach", html):
        fail(
            "趋势图横轴标签仍用 [0, 2, lastIdx]：恰好 2 个时间点时 s.pts[2] 越界，"
            "整张趋势图渲染失败"
        )


def check_footer_contract(html: str) -> None:
    # 页脚只保留统一 AI 提示句；旧版「基于 N 份数据 + 时间范围」口径已废弃，
    # 时间信息应落在时间轴条目、来源清单与 encounter.summary。
    if re.search(
        r"本内容基于\s*\d+\s*份数据|时间范围为\s*\d{4}\s*年|时间范围为\s*\d{4}-\d{2}-\d{2}",
        html,
    ):
        fail(
            "页脚仍含数据份数/时间范围口径；按技能规范页脚只保留"
            "「内容由 AI 生成，请仔细鉴别」，时间口径写入时间轴与来源清单"
        )


def check_built_placeholders(html: str) -> None:
    """交付页不得残留空白骨架的占位块；空白模板自检（--blank）不调用本检查。"""
    preview = re.search(r'id="h-tl-prev"[\s\S]*?</section>', html)
    if preview and re.search(r'class="tl-t">\s*待确认\s*<', preview.group(0)):
        fail(
            "概览「全病程时间轴」预览残留空白模板占位行（.tl-t 仍为「待确认」），"
            "应由构建器填充真实事件或删除该区块"
        )
    if re.search(
        r'<p class="rd-k">\s*待确认\s*</p>\s*<p class="rd-v">\s*待确认\s*</p>', html
    ):
        fail("指标趋势「趋势判读」残留空白模板占位（待确认/待确认），应填充事实或整块删除")
    if "全景病历-指标趋势-待确认.csv" in html:
        fail("CSV 导出文件名仍为占位「全景病历-指标趋势-待确认.csv」")


ALLOWED_TAG_COLORS = {"danger", "warn", "ok", "brand", "img", "path"}

# 模板里本来就该原样保留的静态 UI 文案，不算残留
STATIC_SENTENCES = {
    "趋势图由脚本绘制，请启用 JavaScript 查看",
}
# 按前缀放行：人体图说明里的「共 N 处」会随针点数变化，不能按整句比对
STATIC_PREFIXES = ("病灶按解剖部位标注", "人体病灶示意图", "本内容基于")


def check_singletons(html: str) -> None:
    """页面级唯一元素与标签色域。这类问题肉眼扫不出来，但会直接毁掉语义。"""
    for cls, label in (("p-name", "患者姓名"), ("dx-name", "主诊断")):
        n = len(re.findall(r'class="%s"' % cls, html))
        if n != 1:
            fail(f"{label}出现 {n} 处（.{cls} 应全页唯一）")

    scope = view_block(html, "view-timeline")
    cur = [c for c in re.findall(r'class="(tl-row[^"]*)"', scope) if "cur" in c.split()]
    if len(cur) > 1:
        fail(f"时间轴有 {len(cur)} 条 .cur，当前事件应唯一")

    colors: set[str] = set()
    for m in re.finditer(r'class="tag((?:\s+[a-zA-Z-]+)+)"', html):
        colors.update(m.group(1).split())
    unknown = sorted(colors - ALLOWED_TAG_COLORS)
    if unknown:
        fail("标签用了未登记的彩色类：" + "、".join(unknown) + "（只允许 danger/warn/ok/brand）")


def check_components(html: str) -> None:
    overview = view_block(html, "view-overview")
    trend = view_block(html, "view-trend")

    risks = len(re.findall(r'class="risk [dwo]"', overview))
    if risks == 0:
        warn("没有风险卡（.risk d/w/o），概览页会缺一块判断")
    elif risks != 3:
        info(f"风险卡 {risks} 张（模板为 3 张，按资料增减即可，标题行不放计数）")

    metrics = len(re.findall(r'class="metric"', overview))
    if metrics < 4:
        warn(f"指标卡只有 {metrics} 张，概览页信息密度偏低")
    reads = len(re.findall(r'class="rd"', overview))
    if reads and reads != 5:
        info(f"综合解读 {reads} 条（模板为 5 条）")
    trend_reads = len(re.findall(r'class="rd"', trend))
    if trend_reads and trend_reads != 3:
        info(f"趋势判读 {trend_reads} 条（模板为 3 条）")
    if "split--single" not in html and "figure-card" not in html:
        warn("既无人体示意图也无 split--single，概览左列可能塌成窄条")


# ---------- 事实层：可机判的「对不对」 ----------

def _ref_bounds(foot_text: str):
    """把「参考 < 5」「参考 115–150」「参考 > 40」解析成 (下限, 上限)。"""
    s = foot_text.replace("&lt;", "<").replace("&gt;", ">").replace("—", "-").replace("–", "-")
    m = re.search(r"参考\s*<\s*([\d.]+)", s)
    if m:
        return (None, float(m.group(1)))
    m = re.search(r"参考\s*>\s*([\d.]+)", s)
    if m:
        return (float(m.group(1)), None)
    m = re.search(r"参考\s*([\d.]+)\s*-\s*([\d.]+)", s)
    if m:
        return (float(m.group(1)), float(m.group(2)))
    return None


def check_metrics(html: str) -> None:
    """主值与参考区间、异常着色三者必须自洽。"""
    scope = view_block(html, "view-overview")
    blocks = re.findall(r'<li class="metric">(.*?)</li>', scope, re.S)
    if not blocks:
        return
    for block in blocks:
        name_m = re.search(r'class="m-name"[^>]*>([^<]+)<', block)
        name = name_m.group(1).strip() if name_m else "?"
        val_m = re.search(r'<span class="v([^"]*)"[^>]*>([^<]+)<', block)
        foot_m = re.search(r'<div class="m-foot"><span>([^<]*)</span>', block)
        if not (val_m and foot_m):
            continue
        bounds = _ref_bounds(foot_m.group(1))
        if bounds is None:
            continue
        try:
            val = float(val_m.group(2).replace(",", "").strip())
        except ValueError:
            continue
        lo, hi = bounds
        over = (lo is not None and val < lo) or (hi is not None and val > hi)
        colored = "w" in val_m.group(1).split() or "d" in val_m.group(1).split()
        if over and not colored:
            fail(f'指标「{name}」{val:g} 超出参考区间，但主值未加 class="v w"')
        elif colored and not over:
            warn(f'指标「{name}」{val:g} 在参考区间内却标了异常色，确认是否有意（变化语义需写进 .m-sub）')


def check_timeline_order(html: str) -> None:
    """时间轴按时间倒序；跨年时月-日会回绕，所以只提示不判死。"""
    scope = view_block(html, "view-timeline")
    seq = [(int(m), int(d)) for m, d in re.findall(r'<div class="tl-date"><em>(\d{2})-(\d{2})</em>', scope)]
    bad = [(i + 1, a, b) for i, (a, b) in enumerate(zip(seq, seq[1:])) if b > a]
    if bad:
        i, a, b = bad[0]
        warn(f"时间轴有 {len(bad)} 处日期未按倒序（第 {i} 条 {a[0]:02d}-{a[1]:02d} 之后是 {b[0]:02d}-{b[1]:02d}）；跨年病例可忽略")


def check_title(html: str) -> None:
    title_m = re.search(r"<title>(.*?)</title>", html, re.S)
    name_m = re.search(r'class="p-name"[^>]*>([^<]+)<', html)
    if not title_m or not name_m:
        return
    title, name = title_m.group(1).strip(), name_m.group(1).strip()
    if name and name not in title:
        warn(f'<title> 里没有患者姓名/代号「{name}」：{title}')


def _sentence_set(html: str) -> set[str]:
    body = html
    body = re.sub(r"<script.*?</script>", " ", body, flags=re.S)
    body = re.sub(r"<style.*?</style>", " ", body, flags=re.S)
    body = re.sub(r"<[^>]+>", "\n", body)
    body = (body.replace("&nbsp;", " ").replace("&lt;", "<")
                .replace("&gt;", ">").replace("&amp;", "&"))
    out = set()
    for chunk in re.split(r"[\n。；;]", body):
        s = re.sub(r"\s+", " ", chunk).strip()
        if len(s) >= 24:
            out.add(s)
    return out


def check_baseline(html: str, template_path: Path) -> None:
    """与模板逐句对比：查出「整句原样留着」的演示文案，补指纹名单的盲区。"""
    if not template_path.is_file():
        info(f"未找到模板，跳过逐句对比：{template_path}")
        return
    tpl = strip_comments(template_path.read_text(encoding="utf-8"))
    if html.strip() == tpl.strip():
        return
    tset = _sentence_set(tpl)
    common = [s for s in _sentence_set(html)
              if s in tset and s not in STATIC_SENTENCES and not s.startswith(STATIC_PREFIXES)]
    if common:
        warn(f"有 {len(common)} 句与模板完全相同，确认是否漏改：{common[0][:36]}…")



def check_empty_sections(html: str) -> None:
    """只留标题的空区块看着像渲染坏了；要么删整块，要么给占位说明。"""
    overview = view_block(html, "view-overview")
    pairs = [
        ('aria-labelledby="h-med"', len(re.findall(r'class="medcard"', html)), "用药"),
        ('id="h-metrics"', len(re.findall(r'class="metric"', overview)), "关键指标"),
        ('id="h-read"', len(re.findall(r'class="rd"', overview)), "综合解读"),
        ('id="h-tl-prev"', len(re.findall(r'class="tl-row', overview)), "时间轴预览"),
    ]
    for anchor, n, label in pairs:
        if anchor in html and n == 0:
            warn(f"「{label}」区块没有内容，删除整块或补一句占位说明")



def _load_anchors() -> dict | None:
    reg = Path(__file__).resolve().parent.parent / "assets" / "organ-anchors.json"
    if not reg.is_file():
        return None
    try:
        return json.loads(reg.read_text(encoding="utf-8"))["organs"]
    except Exception:
        return None


def check_bodymap(html: str, require_pins: bool = True) -> None:
    """人体图：病灶模式校验图片/针点；无病灶模式必须真正移除图卡并改单列。"""
    fig = re.search(r'<figure[^>]*class="figure-card"[^>]*>', html)
    if not fig:
        if "record-page-mode=\"no-lesion\"" in html:
            split = re.search(r'<div[^>]*class="([^"]*\bsplit\b[^"]*)"[^>]*>', html)
            classes = split.group(1).split() if split else []
            if "split--single" not in classes:
                fail("no-lesion 页面必须在实际 .split 元素上保留 split--single 类")
            if not re.search(
                r"\.split--single\s*\{[^}]*grid-template-columns\s*:\s*"
                r"minmax\(\s*0\s*,\s*1fr\s*\)[^}]*\}",
                html,
                re.S,
            ):
                fail("no-lesion 页面缺少有效的 .split--single 单列 CSS 规则")
            if "split--single" in classes and split:
                return
        else:
            fail(
                "缺少人体图区块（.figure-card）；若非病灶/纯检查报告，"
                "必须声明 record-page-mode=\"no-lesion\" 并使用 split--single"
            )
        return
    if "record-page-mode=\"no-lesion\"" in html:
        fail("声明 no-lesion 的页面不得保留空或非空 .figure-card；有病灶标注时应使用 lesion-map")
        return
    fig_block = re.search(r'<figure[^>]*class="figure-card".*?</figure>', html, re.S)
    inside = fig_block.group(0) if fig_block else ""
    for token, label in (("<figcaption", "figcaption"), ('class="map-legend"', "图例 .map-legend"), ('class="map-note"', "说明 .map-note")):
        if token in inside:
            fail(f"人体图下方仍有文字（{label}）：病灶名称只贴在图上（.pin-lb），图下不放任何文字")
    sex = re.search(r'data-sex="([^"]+)"', fig.group(0))
    sex_val = sex.group(1) if sex else ""
    if sex_val not in {"male", "female"}:
        fail("人体图 data-sex 必须是 male 或 female")

    # 四张底图必须完整：性别 × 主题四个组合各一张，src 为有效内联 PNG。
    # 缺任何一张，对应性别/主题下会四图全隐——图卡塌成一条、气泡漂到卡片外，
    # 页面上看着像「渲染正常但没有图」，是最难被肉眼发现的失败方式。
    combo: set[tuple[str, str]] = set()
    for tag in re.findall(r"<img\b[^>]*>", inside):
        cls = re.search(r'class="([^"]*)"', tag)
        if not cls or "bmap" not in cls.group(1).split():
            continue
        classes = cls.group(1).split()
        s = "male" if "bmap--male" in classes else ("female" if "bmap--female" in classes else None)
        t = "light" if "bmap--light" in classes else ("dark" if "bmap--dark" in classes else None)
        if not s or not t:
            fail(f"人体底图 class 不完整（需 bmap--male/female + bmap--light/dark）：{cls.group(1)}")
            continue
        src = re.search(r'src="([^"]*)"', tag)
        payload = src.group(1) if src else ""
        if not payload.startswith("data:image/png;base64,") or len(payload) < 5000:
            fail(f"人体底图 {s}-{t} 的 src 不是有效内联 PNG（长度 {len(payload)}），该图会加载失败并压塌图卡")
        combo.add((s, t))
    for s, t in (("male", "light"), ("male", "dark"), ("female", "light"), ("female", "dark")):
        if (s, t) not in combo:
            fail(f"缺少人体底图 {s}-{t}；四张性别×主题底图必须全部保留")
    if sex_val in {"male", "female"}:
        for t in ("light", "dark"):
            if (sex_val, t) not in combo:
                fail(f"data-sex={sex_val} 但缺少 {sex_val}-{t} 底图，该主题下人体图会整块空白")

    pins = re.findall(r'<span class="pin"([^>]*)>(.*?)</span>\s*</span>', html, re.S)
    if not pins:
        if require_pins:
            fail("人体图没有任何病灶标注（.pin）")
        return
    if "resolvePinLabels" not in html:
        fail(
            "人体图气泡缺少同侧防重叠逻辑 resolvePinLabels：模板脚本已升级，"
            "请用最新 blank/母版重新构建，不要沿用旧 HTML 骨架"
        )
    anchors = _load_anchors()
    sex_key = sex.group(1) if sex else ""
    for i, (attrs, body) in enumerate(pins, 1):
        organ = re.search(r'data-organ="([^"]+)"', attrs)
        if not organ:
            fail(f"第 {i} 个 .pin 缺少 data-organ（用 scripts/place_pins.py 生成，不要手写坐标）")
        elif anchors and organ.group(1) != "custom":
            key = organ.group(1)
            if key not in anchors:
                fail(f"第 {i} 个 .pin 的 data-organ「{key}」不在锚点库里")
            elif anchors[key].get(sex_key):
                ax, ay = anchors[key][sex_key]
                x0 = re.search(r"--x:\s*([\d.]+)%", attrs)
                y0 = re.search(r"--y:\s*([\d.]+)%", attrs)
                if x0 and y0 and (abs(float(x0.group(1)) - ax) > 0.8 or abs(float(y0.group(1)) - ay) > 0.8):
                    warn(f"第 {i} 个 .pin（{key}）坐标与锚点不一致：页面 {x0.group(1)}/{y0.group(1)} vs 锚点 {ax}/{ay}")
        x = re.search(r"--x:\s*([\d.]+)%", attrs)
        y = re.search(r"--y:\s*([\d.]+)%", attrs)
        if not x or not y:
            fail(f"第 {i} 个 .pin 缺少 --x/--y 坐标")
            continue
        vx, vy = float(x.group(1)), float(y.group(1))
        if not (0 <= vx <= 100 and 0 <= vy <= 100):
            fail(f"第 {i} 个 .pin 坐标越界：{vx}% / {vy}%")
    for i, (attrs, body) in enumerate(pins, 1):
        text = re.sub(r"<[^>]+>", " ", body)
        text = re.sub(r"\s+", " ", text).strip()
        if not text:
            fail(f"第 {i} 个 .pin 没有病灶名称（.pin-lb 为空）")
        elif len(text) > 24:
            warn(
                f"第 {i} 个 .pin 名称 {len(text)} 字，偏长：气泡按短药丸设计，"
                "建议 ≤18 字单行（部位+关键尺寸），完整描述放到风险卡/解读"
            )
        elif "<br" in body:
            lb_html = re.search(r'<span class="pin-lb">(.*?)</span>', body, re.S)
            if lb_html:
                lines = [
                    re.sub(r"<[^>]+>", "", part).strip()
                    for part in re.split(r"<br\s*/?>", lb_html.group(1))
                ]
                if lines and max(len(line) for line in lines) > 16:
                    warn(f"第 {i} 个 .pin 多行标签的某一行超过 14–16 字，窄列下会折行增高并压盖相邻气泡")
    if len(pins) > 4:
        warn(f"人体图有 {len(pins)} 个标注，超过 4 个容易互相压盖，考虑合并")



def main() -> int:
    parser = argparse.ArgumentParser(description="全景病历 HTML 交付校验")
    parser.add_argument("file", help="待校验的 HTML 文件")
    parser.add_argument("--allow", action="append", default=[], help="放行的演示指纹（可多次）")
    parser.add_argument("--skip-demo", action="store_true", help="跳过演示数据检查（模板自检用）")
    parser.add_argument("--blank", action="store_true",
                        help="空白骨架模板自检：允许 0 病灶标注与空 SERIES")
    parser.add_argument("--quiet", action="store_true", help="只输出 FAIL 与汇总")
    parser.add_argument("--template", default=str(Path(__file__).resolve().parent.parent / "assets" / "panoramic-record-template.html"),
                        help="逐句对比用的模板路径")
    parser.add_argument("--no-baseline", action="store_true", help="跳过与模板的逐句对比")
    args = parser.parse_args()

    path = Path(args.file)
    if not path.is_file():
        print(f"[FAIL] 文件不存在：{path}")
        return 1

    raw = path.read_text(encoding="utf-8", errors="replace")
    html = strip_comments(raw)
    allow = set(args.allow)

    check_basics(html)
    check_ids(html)
    check_external(html)
    check_fonts(html)
    check_decorations(html)
    if not args.skip_demo:
        check_demo(html, allow)
    check_counts(html)
    check_tab_counts(html, allow_empty_trend=args.blank)
    check_series(html, allow_empty=args.blank)
    check_chart_script(html)
    check_components(html)
    check_singletons(html)
    check_empty_sections(html)
    check_footer_contract(html)
    if not args.blank:
        check_built_placeholders(html)
    check_bodymap(html, require_pins=not args.blank)
    check_metrics(html)
    check_timeline_order(html)
    check_title(html)
    if not args.no_baseline and not args.skip_demo:
        check_baseline(html, Path(args.template))

    size_kb = path.stat().st_size / 1024
    print(f"文件：{path}（{size_kb:.1f} KB，{len(raw.splitlines())} 行）")
    for msg in failures:
        print(f"[FAIL] {msg}")
    if not args.quiet:
        for msg in warnings:
            print(f"[WARN] {msg}")
        for msg in notes:
            print(f"[INFO] {msg}")
    print(
        f"结果：{len(failures)} FAIL / {len(warnings)} WARN"
        f" —— {'未通过，先修 FAIL' if failures else '通过（WARN 需逐条判断）'}"
    )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())