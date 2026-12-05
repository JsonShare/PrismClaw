#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""校验脚本变异测试：每次只注入一个缺陷，看 check_output.py 能不能抓到。

用法：python3 tests/run_mutants.py（缺用例页会自动先生成）
"""
import re
import subprocess
import sys
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
BASE = Path(__file__).resolve().parent / "build" / "case-gastric.html"
if not BASE.is_file():
    import subprocess as _sp
    _sp.run([sys.executable, str(Path(__file__).resolve().parent / "make_case.py")], check=True)
CHECK = str(SKILL / "scripts" / "check_output.py")
import tempfile
OUT = Path(tempfile.mkdtemp(prefix="prh-mut-"))
base = BASE.read_text(encoding="utf-8")


def css(html, rule):
    return html.replace("</style>", rule + "\n</style>", 1)


def rep(html, old, new):
    assert old in html, old[:40]
    return html.replace(old, new, 1)


def mut_tl_order(h):
    """只改时间轴视图里的日期，别命中概览页的预览行。"""
    i = h.find('id="tlCard"')
    j = h.find('<em>03-14</em>', i)
    assert j > 0
    return h[:j] + '<em>03-11</em>' + h[j + len('<em>03-14</em>'):]


def mut_baseline(h):
    """插在概览视图内（spec 视图之前才会被逐句对比扫到）。"""
    anchor = '<div class="read" id="readBody">'
    i = h.find(anchor)
    assert i > 0
    return h[:i] + '<p class="rd"><span class="rd-k">核对</span><span class="rd-v">抗凝与血小板下降并存，任何抗凝启动前需复核凝血四项、血小板及出血征象。</span></p>\n      ' + h[i:]


def mut_dup_cur(h):
    """只改时间轴视图里的那一处，避免命中概览页的预览行（预览与时间轴各有一条 .cur 是正常的）。"""
    i = h.find('id="tlCard"')
    key = '<div class="tl-row same" data-t="检验">'
    j = h.find(key, i)
    assert j > 0
    return h[:j] + '<div class="tl-row cur same" data-t="检验">' + h[j + len(key):]



def mut_caption_back(h):
    """图下又长出一行说明文字（v1.10 起禁止）。"""
    key = '      </div>\n    </figure>'
    assert key in h
    return h.replace(key, '      </div>\n      <figcaption>共 2 处 · 示意图不替代影像报告</figcaption>\n    </figure>', 1)


def mut_pin_label_empty(h):
    """把第一处病灶名称清空：图上只剩点，没有名称。"""
    mm = re.search(r'(<span class="pin-lb">)(.*?)(</span>)', h, re.S)
    assert mm, "pin-lb not found"
    return h[:mm.start()] + mm.group(1) + mm.group(3) + h[mm.end():]

# (id, 说明, 期望类别, 期望正则, 变换, 额外参数)
CASES = [
    ("demo_patient", "残留演示患者姓名", "FAIL", r"残留演示病例数据", lambda h: rep(h, "陈美娟", "李国栋"), []),
    ("demo_date", "残留演示日期（仅提示）", "WARN", r"疑似演示日期", lambda h: rep(h, "住院 8 天", "住院 8 天（08-31 起）"), []),
    ("ext_css", "外部样式表", "FAIL", r"外部资源|外部样式表", lambda h: h.replace("</head>", '<link rel="stylesheet" href="//cdn.example.com/a.css">\n</head>', 1), []),
    ("ext_js", "外部脚本", "FAIL", r"外部资源", lambda h: h.replace("</body>", '<script src="https://cdn.example.com/a.js"></script>\n</body>', 1), []),
    ("import", "CSS @import", "FAIL", r"@import", lambda h: css(h, "@import url('https://x.com/a.css');"), []),
    ("font_small", "字号低于 13", "FAIL", r"字号越界", lambda h: css(h, ".zz{font-size:12px}"), []),
    ("font_big", "字号高于 20", "FAIL", r"字号越界", lambda h: css(h, ".zz{font-size:24px}"), []),
    ("font_hard", "写死 px 字号（仅提示）", "WARN", r"写死 px 字号", lambda h: css(h, ".zz{font-size:15px}"), []),
    ("gradient", "线性渐变", "FAIL", r"渐变", lambda h: css(h, ".zz{background:linear-gradient(#fff,#eee)}"), []),
    ("shadow", "投影", "FAIL", r"投影", lambda h: css(h, ".zz{box-shadow:0 1px 2px rgba(0,0,0,.2)}"), []),
    ("keyframes", "关键帧动画", "FAIL", r"关键帧动画", lambda h: css(h, "@keyframes spin{to{transform:rotate(360deg)}}"), []),
    ("anim", "animation 属性", "FAIL", r"animation", lambda h: css(h, ".zz{animation:spin 2s linear infinite}"), []),
    ("aspect", "图表拉伸", "FAIL", r"preserveAspectRatio", lambda h: h.replace('<svg width="16" height="16"', '<svg preserveAspectRatio="none" width="16" height="16"', 1), []),
    ("chip_all", "筛选「全部」计数错", "FAIL", r"时间轴「全部」计数", lambda h: rep(h, '全部<span class="c">(8)</span>', '全部<span class="c">(9)</span>'), []),
    ("chip_type", "筛选分类计数错", "FAIL", r"时间轴筛选「诊疗」", lambda h: rep(h, '诊疗<span class="c">(4)</span>', '诊疗<span class="c">(3)</span>'), []),
    ("tab_trend", "Tab 计数错", "FAIL", r"导航 Tab「指标趋势」", lambda h: rep(h, '指标趋势<span class="c">4</span>', '指标趋势<span class="c">5</span>'), []),
    ("series_one", "趋势项只有 1 个时间点（模板已降级）", "WARN", r"已从趋势图剔除", lambda h: rep(h, "pts:[['01-20',12.4],['01-27',18.2],['02-20',26.5],['03-12',38.6]]", "pts:[['03-12',38.6]]"), []),
    ("missing_id", "结构 id 被改名", "FAIL", r"缺少必需结构 id", lambda h: rep(h, 'id="view-trend"', 'id="view-trend-x"'), []),
    ("comment_only", "注释里出现 linear-gradient（不应误报）", "PASS", r"^(?!.*FAIL)", lambda h: css(h, "/* linear-gradient / box-shadow 一律禁止，此处仅注释 */"), []),
    # —— 覆盖缺口探针：脚本大概率抓不到，用来量化缺口 ——
    ("dup_cur", "时间轴出现两个当前事件", "FAIL", r"当前事件应唯一", mut_dup_cur, []),
    ("dup_dxname", "主诊断出现两处", "FAIL", r"主诊断出现 2 处", lambda h: rep(h, "</header>", '<p class="dx-name">重复主诊断</p>\n</header>'), []),
    ("tag_color", "标签用了未登记的彩色类", "FAIL", r"未登记的彩色类", lambda h: rep(h, '<li class="tag warn">化疗后贫血</li>', '<li class="tag purple">化疗后贫血</li>'), []),
    ("metric_color", "越界数值未着色", "FAIL", r"超出参考区间", lambda h: rep(h, '<span class="v w">38.6</span>', '<span class="v">38.6</span>'), []),
    ("tl_order", "时间轴顺序颠倒", "WARN", r"未按倒序", mut_tl_order, []),
    ("title_name", "标题里没有患者姓名", "WARN", r"没有患者姓名", lambda h: rep(h, "<title>全景病历 · 陈美娟 · 胃肠外科</title>", "<title>全景病历</title>"), []),
    ("baseline", "整句模板文案残留", "WARN", r"与模板完全相同", mut_baseline, []),
    ("pin_no_organ", "针点缺 data-organ", "FAIL", r"缺少 data-organ", lambda h: rep(h, 'data-organ="stomach" ', ''), []),
    ("pin_drift", "针点坐标偏离锚点", "WARN", r"坐标与锚点不一致", lambda h: rep(h, '--x:57%;--y:32.6%', '--x:61%;--y:32.6%'), []),
    ("pin_label_empty", "针点没有病灶名称", "FAIL", r"没有病灶名称", mut_pin_label_empty, []),
    ("caption_back", "图下又出现说明文字", "FAIL", r"人体图下方仍有文字", mut_caption_back, []),
]

rows = []
for cid, desc, kind, pattern, fn, extra in CASES:
    html = fn(base)
    f = OUT / f"{cid}.html"
    f.write_text(html, encoding="utf-8")
    proc = subprocess.run([sys.executable, CHECK, str(f)] + extra, capture_output=True, text=True)
    out = proc.stdout
    fails = [ln for ln in out.splitlines() if ln.startswith("[FAIL]")]
    warns = [ln for ln in out.splitlines() if ln.startswith("[WARN]")]
    hit = bool(re.search(pattern, "\n".join(fails + warns if kind == "WARN" else fails), re.M))
    if kind == "PASS":
        ok = not fails
    elif kind == "GAP":
        ok = not hit  # 命中即说明缺口被补上了（意外）；未命中=已知缺口
    else:
        ok = hit
    rows.append((cid, desc, kind, "命中" if hit else "未命中", "OK" if ok else "缺口", proc.returncode,
                 (fails[0][:80] if fails else (warns[0][:80] if warns else ""))))

w = max(len(r[1]) for r in rows)
print(f"{'用例':<14}{'说明':<{w}}  期望    结果   脚本  首个输出")
for cid, desc, kind, hit, verdict, rc, first in rows:
    print(f"{cid:<14}{desc:<{w}}  {kind:<6}  {hit:<4}  {verdict:<5} {rc}   {first}")

missed = [r for r in rows if r[4] == "缺口"]
print(f"\n合计 {len(rows)} 例，检出/符合预期 {len(rows) - len(missed)} 例，缺口 {len(missed)} 例")
for r in missed:
    print("  - 缺口:", r[0], r[1])