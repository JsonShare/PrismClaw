#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从演示母版派生「空白骨架」模板。

母版 assets/panoramic-record-template.html 通篇是演示病例（李国栋、湖南省肿瘤医院、
右肺下叶鳞状细胞癌、cT4N3M1c 等），只用于开发时复制后改数据，**不能直接交付给用户**。
用户主动索取「空白模板 / 骨架页」时，交付本脚本产出的 panoramic-record-blank.html：
结构、样式、脚本与母版完全一致，全部患者数据槽位换成「待确认」，不保留任何演示指纹。

母版改版后重跑本脚本，保证两个模板的结构与脚本不漂移。

用法:
    python3 scripts/make_blank_template.py
    python3 scripts/check_output.py assets/panoramic-record-blank.html --blank
"""

from __future__ import annotations

import re
import sys
from pathlib import Path

from bs4 import BeautifulSoup

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "assets" / "panoramic-record-template.html"
DST = ROOT / "assets" / "panoramic-record-blank.html"
BLANK = "待确认"

BLANK_SERIES = """var SERIES = [
    {t:'待确认', sub:'指标名称', u:'—', ref:[0,999], refLabel:'参考范围待确认',
     last:'—', pts:[]}
  ];"""


def set_text(el, value: str) -> None:
    """把叶子元素的内容换成占位文本；元素不存在时静默跳过。"""
    if el is not None:
        el.string = value


def blank_row(row) -> None:
    """把一条时间轴行清成占位：日期、标题、描述换成待确认，类型片与文书片删除。"""
    row["class"] = ["tl-row", "cur"]
    row["data-t"] = "诊疗"
    set_text(row.select_one(".tl-date em"), BLANK)
    for sp in row.select(".tl-date span"):
        sp.decompose()
    for tag in row.select(".tl-t .tag"):
        tag.decompose()
    set_text(row.select_one(".tl-t"), BLANK)
    set_text(row.select_one(".tl-d"), BLANK)
    for e in row.select(".tl-e"):
        e.decompose()


def build() -> None:
    soup = BeautifulSoup(SRC.read_text(encoding="utf-8"), "html.parser")

    # 0 · 文档头
    set_text(soup.title, f"全景病历 · {BLANK} · {BLANK}")

    # 1 · 患者抬头
    for sel in (".p-name", ".p-meta", ".dx-name", ".dx-sum"):
        set_text(soup.select_one(sel), BLANK)
    dxline = soup.select_one(".dx-line")
    if dxline:
        first = dxline.find("span", recursive=False)
        set_text(first, BLANK)
    cycle = soup.select_one(".cycle")
    if cycle:
        spans = cycle.find_all("span", recursive=False)
        if spans:
            set_text(spans[0], BLANK)
        segs = cycle.select_one(".segs")
        if segs:
            for seg in segs.find_all("i"):
                seg.attrs.pop("class", None)
        if len(spans) >= 3:
            set_text(spans[-1], "—")

    # 2 · 状态标签只留一个占位
    tags = soup.select_one("ul.tags")
    if tags:
        items = tags.find_all("li", recursive=False)
        for li in items[1:]:
            li.decompose()
        if items:
            items[0]["class"] = ["tag"]
            set_text(items[0], BLANK)

    # 3 · 人体图：去掉演示病灶，计数归零
    fig = soup.select_one("figure.figure-card")
    if fig:
        fig["aria-label"] = "人体病灶示意图 · 共 0 处 · 示意图不替代影像报告"
        for pin in fig.select(".pin"):
            pin.decompose()
        for img in fig.find_all("img"):
            img["alt"] = "人体示意图"

    # 4 · 风险卡
    for risk in soup.select(".risks .risk"):
        set_text(risk.select_one(".risk-cnt"), "0 条依据")
        set_text(risk.select_one(".risk-t"), BLANK)
        for dd in risk.select(".risk-facts dd"):
            set_text(dd, BLANK)
        for evi in risk.select(".evi"):
            evi.decompose()

    # 5 · 指标卡：留 4 张占位
    metrics = soup.select("#view-overview .metric")
    for m in metrics[4:]:
        m.decompose()
    for m in metrics[:4]:
        set_text(m.select_one(".m-name"), BLANK)
        set_text(m.select_one(".m-src"), BLANK)
        val = m.select_one(".m-val .v")
        if val:
            val["class"] = ["v"]
            set_text(val, BLANK)
        for u in m.select(".m-val .u"):
            u.decompose()
        for sub in m.select(".m-sub"):
            sub.decompose()
        for foot in m.select(".m-foot span"):
            set_text(foot, BLANK)

    # 6 · 综合解读
    for rd in soup.select("#view-overview .read .rd"):
        set_text(rd.select_one(".rd-k"), BLANK)
        set_text(rd.select_one(".rd-v"), BLANK)

    # 7 · 用药整块删除（没有用药不留空壳）
    med_head = soup.find(id="h-med")
    if med_head:
        section = med_head.find_parent("section")
        if section:
            section.decompose()

    # 8 · 时间轴预览只留 1 条
    preview = soup.select("#view-overview .tl-row")
    for row in preview[1:]:
        row.decompose()
    if preview:
        blank_row(preview[0])

    # 9 · 全病程时间轴只留 1 条，筛选计数同步
    rows = soup.select("#view-timeline .tl-row")
    for row in rows[1:]:
        row.decompose()
    if rows:
        blank_row(rows[0])
    for chip in soup.select("#tlFilter .fchip"):
        kind = chip.get("data-t")
        set_text(chip.select_one(".c"), f"({1 if kind in ('all', '诊疗') else 0})")
    set_text(soup.select_one("#tlCount"), "当前显示 1 条")

    # 10 · 趋势判读
    for rd in soup.select("#view-trend .rd"):
        set_text(rd.select_one(".rd-k"), BLANK)
        set_text(rd.select_one(".rd-v"), BLANK)

    # 11 · 导航 Tab 计数
    for tab in soup.select(".tab[data-view]"):
        if tab.get("data-view") in ("timeline", "trend"):
            set_text(tab.select_one(".c"), "1")

    # 12 · 页脚
    set_text(
        soup.select_one("footer.foot p"),
        f"本内容基于 0 份数据整理而成，时间范围为 {BLANK} 至 {BLANK}；内容由 AI 生成，请仔细甄别。",
    )

    # 13 · MDT 摘要弹窗：静态演示内容清空
    mdt = soup.find(id="mdtDialog")
    if mdt:
        set_text(mdt.select_one(".dlg-h p"), f"患者 {BLANK} · {BLANK} · {BLANK}")
        body = mdt.select_one("#mdtBody")
        if body:
            body.clear()
            note = soup.new_tag("p")
            note.string = "MDT 摘要按已填写的病例资料汇总，此处为空白骨架。"
            body.append(note)

    out = str(soup)
    out, n = re.subn(r"var SERIES\s*=\s*\[[\s\S]*?\];", BLANK_SERIES, out, count=1)
    if n != 1:
        print("[WARN] 未找到 SERIES 数组，趋势视图可能残留演示数据", file=sys.stderr)
    # CSV 导出文件名里的演示日期也藏在 JS 里，必须一起换掉
    out = re.sub(r"全景病历-指标趋势-[0-9-]+\.csv", f"全景病历-指标趋势-{BLANK}.csv", out)
    # MDT 弹窗底部固定说明里的「原型演示」字样换成中性表述
    out = out.replace("原型演示：", "说明：")

    DST.write_text(out, encoding="utf-8")
    print(f"已生成：{DST.relative_to(ROOT)}（{DST.stat().st_size / 1024:.1f} KB）")


if __name__ == "__main__":
    build()
