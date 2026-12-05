#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按 SKILL.md 的流程，把模板换成一个非演示病例（胃癌肝转移），用于技能自测。

用法：python3 tests/make_case.py → 生成 tests/build/case-gastric.html
"""
import re
from pathlib import Path

SKILL = Path(__file__).resolve().parent.parent
tpl = (SKILL / "assets/panoramic-record-template.html").read_text(encoding="utf-8")
h = tpl


def match_end(html: str, start: int) -> int:
    tag = re.match(r"<([a-zA-Z0-9]+)", html[start:]).group(1)
    depth = 0
    for m in re.finditer(r"</?%s\b[^>]*>" % tag, html[start:]):
        chunk = m.group(0)
        if chunk.startswith("</"):
            depth -= 1
            if depth == 0:
                return start + m.end()
        elif not chunk.endswith("/>"):
            depth += 1
    raise RuntimeError("unclosed " + tag)


def splice(html: str, open_tag: str, new_html: str, after: str | None = None) -> str:
    base = 0
    if after:
        j = html.find(after)
        assert j >= 0, "anchor missing: " + after
        base = j
    i = html.find(open_tag, base)
    assert i >= 0, "open tag missing: " + open_tag
    return html[:i] + new_html + html[match_end(html, i):]


def rep(html: str, old: str, new: str) -> str:
    assert old in html, "text missing: " + old[:40]
    return html.replace(old, new, 1)


# ---------- 1 · 抬头 ----------
h = splice(h, '<ul class="tags">', """<ul class="tags">
      <li class="tag danger">肝转移</li>
      <li class="tag warn">化疗后贫血</li>
      <li class="tag">既往胆囊切除 2019</li>
    </ul>""")
h = rep(h, '<h1 class="p-name">李国栋</h1>', '<h1 class="p-name">陈美娟</h1>')
h = rep(h, '<span class="p-meta">男 · 62 岁</span>', '<span class="p-meta">女 · 57 岁</span>')
h = rep(h, '<h2 class="dx-name">右肺下叶鳞状细胞癌</h2>', '<h2 class="dx-name">胃窦腺癌</h2>')
h = rep(h, '<span>cT4N3M1c · Ⅳ 期</span>', '<span>cT3N2M1 · Ⅳ 期</span>')
h = rep(
    h,
    '<span class="cycle"><span>一线 TC + 免疫</span><span class="segs" aria-hidden="true"><i class="on"></i><i></i><i></i><i></i></span><span>1/4</span></span>',
    '<span class="cycle"><span>一线 SOX + 免疫</span><span class="segs" aria-hidden="true"><i class="on"></i><i class="on"></i><i></i><i></i><i></i><i></i></span><span>2/6</span></span>',
)
h = rep(
    h,
    '<p class="dx-sum">Ⅳ 期右肺下叶鳞癌，一线 TC+免疫首周期因肺部感染中断，10-04 出院，下程治疗尚未开始。</p>',
    '<p class="dx-sum">Ⅳ 期胃窦腺癌伴肝转移，一线 SOX+免疫完成 2 周期，03-18 出院；第 3 周期前需复查评估肝转移灶。</p>',
)
h = rep(h, '<title>全景病历 · 李国栋 · 胸部肿瘤内科</title>', '<title>全景病历 · 陈美娟 · 胃肠外科</title>')

RISKS = """<div class="risks">
      <article class="risk d">
        <header class="risk-top">
          <span class="risk-no">01</span>
          <span class="risk-tag">关注</span>
          <span class="risk-cnt">3 条依据</span>
        </header>
        <h3 class="risk-t">肝转移灶较基线增大，一线方案疗效待评估</h3>
        <dl class="risk-facts">
          <div><dt>现状</dt><dd>01-26 基线 CT 肝右叶转移灶 33×24 mm，03-14 复查增至 <span class="hl">42×31 mm</span>；CEA 12.4 → 38.6 ng/mL、CA19-9 45 → 210 U/mL 同向抬升。</dd></div>
          <div><dt>判断</dt><dd>两项影像与标志物同向恶化，倾向<span class="bad">疾病进展</span>；第 3 周期前需完成疗效评估并决定是否换线。</dd></div>
        </dl>
        <ul class="evi">
          <li>肝转移灶 42×31 mm</li>
          <li class="d">CEA 38.6 ng/mL</li>
          <li class="w">CA19-9 210 U/mL</li>
        </ul>
      </article>

      <article class="risk w">
        <header class="risk-top">
          <span class="risk-no">02</span>
          <span class="risk-tag">重点</span>
          <span class="risk-cnt">3 条依据</span>
        </header>
        <h3 class="risk-t">化疗后贫血与低白蛋白，需营养与输血评估</h3>
        <dl class="risk-facts">
          <div><dt>现状</dt><dd>血红蛋白 128 → 121 → 108 → <span class="hl">96 g/L</span> 逐周期下降，白蛋白 34.2 g/L，近 2 周体重下降 2.1 kg。</dd></div>
          <div><dt>判断</dt><dd>贫血已达中度，<span class="bad">下一周期化疗耐受性下降</span>；需评估铁代谢、营养支持与是否延迟给药。</dd></div>
        </dl>
        <ul class="evi">
          <li class="w">Hb 96 g/L</li>
          <li>白蛋白 34.2 g/L</li>
          <li>体重下降 2.1 kg</li>
        </ul>
      </article>

      <article class="risk o">
        <header class="risk-top">
          <span class="risk-no">03</span>
          <span class="risk-tag">观察</span>
          <span class="risk-cnt">2 条依据</span>
        </header>
        <h3 class="risk-t">奥沙利铂神经毒性与后续周期衔接</h3>
        <dl class="risk-facts">
          <div><dt>现状</dt><dd>第 2 周期后出现双手麻木，按 CTCAE 为 1 级；累计剂量 260 mg/m²，尚未达停药阈值。</dd></div>
          <div><dt>判断</dt><dd>症状可逆但会累积，<span class="bad">需在每周期前记录分级</span>；2 级以上需减量或延长间隔。</dd></div>
        </dl>
        <ul class="evi">
          <li>双手麻木 1 级</li>
          <li class="w">累计 260 mg/m²</li>
        </ul>
      </article>
    </div>"""
h = splice(h, '<div class="risks">', RISKS)


# ---------- 3 · 人体图：女性 + 胃窦、肝右叶两处标注 ----------
h = h.replace('<figure class="figure-card" data-sex="male"', '<figure class="figure-card" data-sex="female"', 1)
h = re.sub(r'\s*<span class="pin"[^>]*>\s*<span class="pin-dot" aria-hidden="true"></span>\s*<span class="pin-lb">.*?</span>\s*</span>', "", h, flags=re.S)
PINS = """        <span class="pin" data-organ="stomach" style="--x:57%;--y:32.6%;--lb:20px">
          <span class="pin-dot" aria-hidden="true"></span>
          <span class="pin-lb">胃窦腺癌</span>
        </span>
        <span class="pin" data-organ="liver" style="--x:38.5%;--y:34.2%;--lb:16px" data-side="left">
          <span class="pin-dot" aria-hidden="true"></span>
          <span class="pin-lb">肝右叶转移<br>42×31 mm</span>
        </span>
"""
h = h.replace('      </div>\n    </figure>', PINS + '      </div>\n    </figure>', 1)
h = h.replace('人体病灶示意图 · 共 3 处', '人体病灶示意图 · 共 2 处', 1)

# ---------- 4 · 指标卡 ----------
METRICS = [
    ("肝右叶转移灶最大径", "影像", "v d", "42×31", "mm", "较基线 +9 mm", "基线 2025-01-26", "2025-03-14"),
    ("癌胚抗原（CEA）", "检验", "v w", "38.6", "ng/mL", "较基线 +26.2", "参考 &lt; 5", "2025-03-12"),
    ("糖类抗原 19-9（CA19-9）", "检验", "v w", "210", "U/mL", "较基线 +165", "参考 &lt; 37", "2025-03-12"),
    ("血红蛋白", "检验", "v w", "96", "g/L", "连续 3 周期下降", "参考 115–150", "2025-03-12"),
    ("白蛋白", "检验", "v w", "34.2", "g/L", "", "参考 40–55", "2025-03-12"),
    ("中性粒细胞绝对值", "检验", "v", "3.1", "×10⁹/L", "", "参考 1.8–6.3", "2025-03-12"),
    ("血小板计数", "检验", "v", "168", "×10⁹/L", "", "参考 125–350", "2025-03-12"),
]
cards = []
for name, src, cls, val, unit, sub, foot_l, foot_r in METRICS:
    sub_html = f'\n          <p class="m-sub">{sub}</p>' if sub else ""
    cards.append(
        f"""      <li class="metric">
        <div class="m-body">
          <div class="m-top"><span class="m-name">{name}</span><span class="m-src">{src}</span></div>
          <p class="m-val"><span class="{cls}">{val}</span><span class="u">{unit}</span></p>{sub_html}
        </div>
        <div class="m-foot"><span>{foot_l}</span><span>{foot_r}</span></div>
      </li>"""
    )
h = splice(h, '<ul class="metrics">', '<ul class="metrics">\n' + "\n\n".join(cards) + "\n    </ul>")

# ---------- 4 · 综合解读 ----------
READS = [
    ("影像", "03-14 胸腹 CT：肝右叶转移灶 <strong>42×31 mm</strong>，较 01-26 基线 33×24 mm 增大；未见新发肺内或腹膜转移灶。"),
    ("肿瘤标志物", "CEA 12.4 → 38.6 ng/mL、CA19-9 45 → <strong>210 U/mL</strong>，两项自第 2 周期后同向抬升，与影像增大方向一致。"),
    ("血液学", "血红蛋白 128 → 121 → 108 → <strong>96 g/L</strong>，白蛋白 34.2 g/L；白细胞与血小板仍在正常区间，未见骨髓抑制证据。"),
    ("治疗耐受", "第 2 周期后双手麻木 1 级，累计奥沙利铂 260 mg/m²；无呕吐与腹泻记录，口服替吉奥依从性良好。"),
    ("待确认", "「肝转移灶 33×24 mm」与「肝内多发结节最大 30 mm」两处描述不一致；病理分级与 MSI 状态未归档。"),
]
rd_html = "\n".join(
    f'        <p class="rd"><span class="rd-k">{k}</span><span class="rd-v">{v}</span></p>' for k, v in READS
)
h = splice(h, '<div class="read" id="readBody">', '<div class="read" id="readBody">\n' + rd_html + "\n      </div>")

# ---------- 5 · 用药 ----------
MEDS = """<div class="mgroups">
      <section class="medcard">
        <div class="medcard-h"><h4>一线化疗与免疫（SOX + PD-1）</h4><span class="n">3 种</span></div>
        <div class="medrow">
          <div>
            <div class="med-name"><b>奥沙利铂</b><span class="tag ok">执行中</span></div>
            <p class="med-sub">02-20 起 · 每 3 周 1 次，已用 2 周期；累计 260 mg/m²</p>
          </div>
          <div class="med-data"><span><b>130 mg/m²</b></span><span>d1 · q3w</span><span>静脉滴注</span></div>
        </div>
        <div class="medrow">
          <div>
            <div class="med-name"><b>替吉奥胶囊</b><span class="tag ok">执行中</span></div>
            <p class="med-sub">02-19 起 · 服 14 天停 7 天；无漏服记录</p>
          </div>
          <div class="med-data"><span><b>60 mg</b></span><span>bid · d1–14</span><span>口服</span></div>
        </div>
        <div class="medrow">
          <div>
            <div class="med-name"><b>卡瑞利珠单抗</b><span class="tag warn">待确认</span></div>
            <p class="med-sub">与化疗同日给药；第 3 周期是否继续用待评估</p>
          </div>
          <div class="med-data"><span><b>200 mg</b></span><span>d1 · q3w</span><span>静脉滴注</span></div>
        </div>
        <p class="med-note">第 2 周期因白细胞 3.1×10⁹/L 未延迟给药；替吉奥按体表面积取 60 mg 档，实际未调整剂量。</p>
      </section>
    </div>
"""

MED_WARN = """    <div class="med-warn">
      <h4><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 4.5L21 20H3z"/><path d="M12 10v4M12 17.2v.1"/></svg>联合用药提醒</h4>
      <ul>
        <li>奥沙利铂与替吉奥同日启动，化疗前需复核血常规与肝功能，Hb &lt; 90 g/L 时应先纠正贫血。</li>
        <li>奥沙利铂累计剂量接近 400 mg/m² 时神经毒性风险上升，每周期前记录麻木分级。</li>
      </ul>
    </div>"""
h = splice(h, '<div class="mgroups">', MEDS)
h = splice(h, '<div class="med-warn">', MED_WARN)

# ---------- 6 · 时间轴（8 条） ----------
EVENTS = [
    ("2025-03-18", "周二", "出院，4 周后返院行第 3 周期", "tag brand", "计划", "诊疗",
     "住院 8 天，出院诊断：胃窦腺癌 cT3N2M1 Ⅳ 期；出院医嘱要求返院前复查血常规与肝肾功能。", ["出院记录"], True, False),
    ("2025-03-16", "周日", "完成第 2 周期 SOX + 免疫", "tag brand", "诊疗", "诊疗",
     "奥沙利铂 130 mg/m² 静脉滴注，替吉奥同步口服；过程顺利，无急性输液反应。", ["化疗记录单", "住院医嘱单"], False, False),
    ("2025-03-14", "周五", "复查胸腹 CT：肝转移灶增大", "tag img", "影像", "影像",
     "肝右叶转移灶 42×31 mm，较 01-26 基线增大 9 mm；未见新发肺内转移。", ["胸腹 CT 报告"], False, False),
    ("2025-03-12", "周三", "肿瘤标志物复查", "tag brand", "检验", "检验",
     "CEA 38.6 ng/mL、CA19-9 210 U/mL；血红蛋白 96 g/L，白蛋白 34.2 g/L。", ["肿瘤标志物报告", "血常规"], False, True),
    ("2025-02-20", "周四", "启动第 1 周期 SOX + 免疫", "tag brand", "诊疗", "诊疗",
     "奥沙利铂 130 mg/m² + 替吉奥 60 mg bid；卡瑞利珠单抗 200 mg 同日给药。", ["化疗记录单", "住院医嘱单"], False, False),
    ("2025-01-28", "周二", "病理确诊胃窦低分化腺癌", "tag path", "病理", "病理",
     "胃窦活检 6 块，低分化腺癌；免疫组化 HER2 1+、PD-L1 CPS 5。", ["病理诊断报告"], False, False),
    ("2025-01-27", "周一", "开始口服替吉奥", "tag brand", "用药", "用药",
     "按体表面积取 60 mg bid，服 14 天停 7 天；首日无不适。", ["住院医嘱单"], False, True),
    ("2025-01-20", "周一", "因上腹隐痛伴消瘦入院", "tag brand", "诊疗", "诊疗",
     "门诊以「胃占位性质待查」收入胃肠外科；入院体重 52.6 kg，较半年前下降 6 kg。", ["入院记录"], False, False),
]


def tl_row(date, week, title, tag_cls, tag_txt, dtype, desc, evi, cur, same):
    cls = "tl-row" + (" cur" if cur else "") + (" same" if same else "")
    evi_html = ("\n            <ul class=\"tl-e\">" + "".join(f"<li>{e}</li>" for e in evi) + "</ul>") if evi else ""
    return f"""      <div class="{cls}" data-t="{dtype}">
        <div class="tl-date"><em>{date[5:]}</em><span>{week}</span></div>
        <div class="tl-dot"><i></i></div>
        <div>
          <p class="tl-t">{title} <span class="{tag_cls}">{tag_txt}</span></p>
          <p class="tl-d">{desc}</p>{evi_html}
        </div>
      </div>"""


all_rows = [tl_row(*e) for e in EVENTS]
h = splice(h, '<div class="timeline">', '<div class="timeline">\n' + "\n".join(all_rows) + "\n    </div>", after='id="tlCard"')
preview = [tl_row(*e) for e in EVENTS[:4]]
h = splice(h, '<div class="card card--flush">', '<div class="card card--flush">\n      <div class="timeline">\n' + "\n".join(preview) + "\n      </div>\n    </div>", after='id="h-tl-prev"')

# 筛选计数
h = splice(h, '<div class="filters plain" id="tlFilter"', """<div class="filters plain" id="tlFilter" role="group" aria-label="按类型筛选时间轴">
    <button class="fchip" type="button" data-t="all" aria-pressed="true">全部<span class="c">(8)</span></button>
    <button class="fchip" type="button" data-t="诊疗" aria-pressed="false">诊疗<span class="c">(4)</span></button>
    <button class="fchip" type="button" data-t="影像" aria-pressed="false">影像<span class="c">(1)</span></button>
    <button class="fchip" type="button" data-t="检验" aria-pressed="false">检验<span class="c">(1)</span></button>
    <button class="fchip" type="button" data-t="用药" aria-pressed="false">用药<span class="c">(1)</span></button>
    <button class="fchip" type="button" data-t="病理" aria-pressed="false">病理<span class="c">(1)</span></button>
  </div>""")
h = rep(h, '<p class="sr" id="tlCount" role="status" aria-live="polite">当前显示 9 条</p>', '<p class="sr" id="tlCount" role="status" aria-live="polite">当前显示 8 条</p>')

# ---------- 7 · 趋势数据 ----------
SERIES = """  var SERIES = [
    {t:'CEA', sub:'癌胚抗原', u:'ng/mL', ref:[0,5], refLabel:'参考 &lt; 5',
     last:'38.6', pts:[['01-20',12.4],['01-27',18.2],['02-20',26.5],['03-12',38.6]]},
    {t:'CA19-9', sub:'糖类抗原 19-9', u:'U/mL', ref:[0,37], refLabel:'参考 &lt; 37',
     last:'210', pts:[['01-20',45],['01-27',78],['02-20',132],['03-12',210]]},
    {t:'血红蛋白', sub:'', u:'g/L', ref:[115,150], refLabel:'参考 115–150',
     last:'96', pts:[['01-20',128],['02-20',121],['03-12',108],['03-16',96]]},
    {t:'肝右叶转移灶最大径', sub:'', u:'mm', ref:[0,33], refLabel:'基线 33', wide:true,
     last:'42', pts:[['01-26',33],['03-14',42]]}
  ];"""
start = h.find("var SERIES = [")
end = h.find("];", start) + 2
h = h[:start] + SERIES + h[end:]

TREND = """<div class="read">
          <div class="rd">
            <p class="rd-k">肿瘤负荷</p>
            <p class="rd-v">CEA 与 CA19-9 自第 2 周期后同步抬升，肝转移灶 33 → 42 mm；两项同向时提示疾病进展的可能性高于检测波动，建议第 3 周期前完成 RECIST 评估。</p>
          </div>
          <div class="rd">
            <p class="rd-k">血液学</p>
            <p class="rd-v">血红蛋白连续 3 个周期下降至 96 g/L，白细胞与血小板无同步下降；更像慢性失血或营养因素，化疗骨髓抑制证据不足。</p>
          </div>
          <div class="rd">
            <p class="rd-k">下一步</p>
            <p class="rd-v">返院时复查增强 CT 与铁代谢，评估是否纠正贫血后再启动第 3 周期；若确认进展，需讨论二线方案。</p>
          </div>
        </div>"""
h = splice(h, '<div class="read">', TREND, after='id="h-tr"')

# ---------- 8 · 通用文案替换 ----------
h = rep(h, "李国栋", "陈美娟")
h = rep(h, "右肺下叶鳞状细胞癌", "胃窦腺癌")
h = rep(h, "<li>血小板 236 → 92 ×10⁹/L 连续下降；Hb 108 g/L</li>", "<li>血红蛋白 128 → 96 g/L 持续下降，考虑化疗后贫血</li>")
h = rep(h, "左房占位与脑腔梗灶相关栓塞风险待明确", "肝转移灶较基线增大，一线方案疗效待评估")
h = re.sub(
    r"<p>患者 [^<]*</p>",
    "<p>患者 陈美娟 · 女 57 岁 · 数据截至 2025-03-18 出院</p>",
    h,
    count=1,
)

# ---------- 10 · MDT 摘要 ----------
MDT = """<div class="dlg-body" id="mdtBody">
    <h3>主诊断</h3>
    <ul>
      <li>胃窦腺癌 cT3N2M1 · Ⅳ 期</li>
      <li>一线 SOX + 免疫 2/6，03-18 出院，返院后行第 3 周期</li>
    </ul>
    <h3>关键指标</h3>
    <ul>
      <li>肝右叶转移灶 42×31 mm（较基线 +9 mm）</li>
      <li>CEA 38.6 ng/mL、CA19-9 210 U/mL</li>
      <li>血红蛋白 96 g/L、白蛋白 34.2 g/L</li>
    </ul>
    <h3>待决策</h3>
    <ul>
      <li>第 3 周期前完成 RECIST 评估，确认是否换线</li>
      <li>贫血纠正与营养支持方案</li>
      <li>奥沙利铂累计剂量与神经毒性监测</li>
    </ul>
  </div>"""
h = splice(h, '<div class="dlg-body" id="mdtBody">', MDT)

# ---------- 11 · 藏在 JS 里的演示日期 ----------
h = rep(h, "全景病历-指标趋势-2024-10-04.csv", "全景病历-指标趋势-2025-03-12.csv")


# ---------- 12 · 导航 Tab 上的计数 ----------
h = rep(h, '全病程时间轴<span class="c">9</span>', '全病程时间轴<span class="c">8</span>')
h = rep(h, '指标趋势<span class="c">5</span>', '指标趋势<span class="c">4</span>')

out = Path(__file__).resolve().parent / "build" / "case-gastric.html"
out.parent.mkdir(parents=True, exist_ok=True)
out.write_text(h, encoding="utf-8")
print("written", out, len(h), "chars")