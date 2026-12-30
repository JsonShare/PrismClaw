#!/usr/bin/env python3
"""Build a sourced panoramic record page from a small JSON view model.

This builder deliberately handles the common laboratory / discharge / conflict
summary path. It does not infer diagnoses, conflicts, reference ranges, or
missing attachments: the caller must supply those facts with source IDs.

Usage:
    python3 build_record_page.py facts.json outbox/record.html [--no-check]
"""

from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any, TypeGuard

from bs4 import BeautifulSoup, Tag

ROOT = Path(__file__).resolve().parent.parent
BLANK_TEMPLATE = ROOT / "assets" / "panoramic-record-blank.html"
CHECKER = ROOT / "scripts" / "check_output.py"
PLACE_PINS = ROOT / "scripts" / "place_pins.py"
PENDING = "待确认"
TIMELINE_TYPES = ("诊疗", "影像", "检验", "用药", "病理")


class BuildError(ValueError):
    pass


def _text(value: object, *, default: str = PENDING) -> str:
    if value is None:
        return default
    text = str(value).strip()
    return text or default


class SourceLabels:
    """把 facts 层的工程锚点 source_id 映射成成品页面可见的文书名。

    source_id 仍用于构建期来源校验和 record-facts.json 机器溯源；HTML 面向
    医生，行内只显示文书类型/标题，同名文书多份时追加日期消歧。
    """

    def __init__(self, sources: list[Any]) -> None:
        self.by_id: dict[str, dict[str, Any]] = {}
        for source in sources:
            if isinstance(source, dict):
                sid = _text(source.get("source_id"), default="")
                if sid:
                    self.by_id[sid] = source
        name_counts = Counter(self.base_name(s) for s in self.by_id.values())
        self._duplicated = {name for name, count in name_counts.items() if count > 1}

    @staticmethod
    def base_name(source: dict[str, Any]) -> str:
        return _text(source.get("type") or source.get("title") or source.get("name"), default="")

    def name(self, source_id: object) -> str:
        key = str(source_id)
        source = self.by_id.get(key)
        if source is None:
            return key
        base = self.base_name(source) or key
        if base in self._duplicated:
            date = _text(source.get("date"), default="")
            if date:
                short = date[5:] if re.match(r"\d{4}-\d{2}-\d{2}", date) else date
                base = f"{base} {short}"
        return base

    def ledger(self, sources: list[Any]) -> str:
        parts: list[str] = []
        for source in sources:
            if not isinstance(source, dict):
                continue
            name = self.base_name(source)
            meta = " · ".join(
                part
                for part in (
                    _text(source.get("date"), default=""),
                    _text(source.get("location"), default=""),
                )
                if part
            )
            parts.append(f"{name}（{meta}）" if meta else name)
        return "；".join(parts)


def _set_text(soup: BeautifulSoup, selector: str, value: str) -> None:
    node = soup.select_one(selector)
    if node is not None:
        node.string = value


def _clear_and_set(node: Tag | None, text: str) -> None:
    if node is not None:
        node.clear()
        node.append(text)


def _remove(node: Tag | None) -> None:
    if node is not None:
        node.decompose()


def _new_tag(
    soup: BeautifulSoup, name: str, *, class_names: list[str] | None = None, text: str = ""
) -> Tag:
    tag = soup.new_tag(name)
    if class_names:
        tag["class"] = class_names
    if text:
        tag.string = text
    return tag


def _require_sources(data: dict[str, Any]) -> dict[str, dict[str, Any]]:
    sources = data.get("sources")
    if sources is None:
        sources = []
    if not isinstance(sources, list):
        raise BuildError("sources 必须是数组")
    by_id: dict[str, dict[str, Any]] = {}
    for source in sources:
        if not isinstance(source, dict):
            raise BuildError("sources[] 必须是对象")
        source_id = _text(source.get("source_id"), default="")
        if not source_id:
            raise BuildError("每个 source 必须有 source_id")
        if source_id in by_id:
            raise BuildError(f"source_id 重复：{source_id}")
        by_id[source_id] = source
    return by_id


def collect_invalid_source_refs(
    items: list[Any], sources: dict[str, dict[str, Any]], label: str
) -> list[str]:
    """Collect every dangling source ID in facts, conflicts and medications."""
    problems: list[str] = []

    def walk(value: object, path: str) -> None:
        if isinstance(value, dict):
            for key, child in value.items():
                child_path = f"{path}.{key}"
                if key == "source_id" and child is not None:
                    if str(child) not in sources:
                        problems.append(f"- {child_path} 引用了不存在的 source_id：{child}")
                elif key == "sources" and child is not None:
                    if not isinstance(child, list):
                        problems.append(f"- {child_path} 必须是 source_id 数组")
                        continue
                    for ref_index, source_id in enumerate(child):
                        if str(source_id) not in sources:
                            problems.append(
                                f"- {child_path}[{ref_index}] 引用了不存在的 source_id：{source_id}"
                            )
                else:
                    walk(child, child_path)
        elif isinstance(value, list):
            for child_index, child in enumerate(value):
                walk(child, f"{path}[{child_index}]")

    if not isinstance(items, list):
        return [f"- {label} 必须是数组"]
    for index, item in enumerate(items):
        if not isinstance(item, dict):
            problems.append(f"- {label}[{index}] 必须是对象")
            continue
        walk(item, f"{label}[{index}]")
    return problems


def _object_field(data: dict[str, Any], key: str) -> dict[str, Any]:
    value = data.get(key)
    if value is None:
        value = {}
    if not isinstance(value, dict):
        raise BuildError(f"{key} 必须是对象")
    return value


def _list_field(data: dict[str, Any], key: str) -> list[Any]:
    value = data.get(key)
    if value is None:
        value = []
    if not isinstance(value, list):
        raise BuildError(f"{key} 必须是数组")
    return value


def _actual_value(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _is_finite_number(value: object) -> TypeGuard[int | float]:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(float(value))
    )


def _number_problem(value: object) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "必须是数字"
    if not math.isfinite(float(value)):
        return "必须是有限数字"
    return None


def _finite_number(value: object, path: str) -> float:
    if not _is_finite_number(value):
        problem = _number_problem(value) or "必须是有限数字"
        raise BuildError(f"{path} {problem}")
    return float(value)


def _preflight_facts(data: dict[str, Any]) -> None:
    """Collect common scalar/shape errors before rendering or writing output."""
    problems: list[str] = []

    patient = data.get("patient")
    if patient is None:
        patient = {}
    if not isinstance(patient, dict):
        problems.append(f"- patient={_actual_value(patient)} 必须是对象或省略")
        patient = {}
    sex = _text(patient.get("sex"), default="")
    if sex not in {"", PENDING, "未知", "未提供", "male", "female"}:
        problems.append(
            f"- patient.sex={_actual_value(patient.get('sex'))} 无效；"
            "只能是 male/female、待确认或省略"
        )
    age = patient.get("age")
    if age is not None:
        if not _is_finite_number(age):
            age_problem = _number_problem(age) or "必须是有限数字"
            problems.append(
                f"- patient.age={_actual_value(age)} {age_problem}；"
                "未知时省略或设为 null，不要写“待确认”"
            )
        elif not 0 <= float(age) <= 130 or float(age) != int(float(age)):
            problems.append(
                f"- patient.age={_actual_value(age)} 必须是 0–130 的整数；"
                "未知时省略或设为 null"
            )

    for index, item in enumerate(_list_field(data, "risks")):
        if not isinstance(item, dict):
            problems.append(f"- risks[{index}] 必须是对象")
            continue
        raw_level = item.get("level")
        level = "" if raw_level is None else str(raw_level).strip()
        if level not in {"d", "w", "o"}:
            problems.append(
                f"- risks[{index}].level={_actual_value(raw_level)} 无效；"
                "只能使用 d=关注、w=重点、o=观察"
            )

    for index, item in enumerate(_list_field(data, "series")):
        if not isinstance(item, dict):
            problems.append(f"- series[{index}] 必须是对象")
            continue
        raw_points = item.get("points")
        if raw_points is None:
            raw_points = []
        if not isinstance(raw_points, list):
            problems.append(f"- series[{index}].points 必须是数组")
            continue
        for point_index, point in enumerate(raw_points):
            path = f"series[{index}].points[{point_index}]"
            if not isinstance(point, (list, tuple)) or len(point) != 2:
                problems.append(f"- {path}={_actual_value(point)} 每项必须是 [MM-DD, 数字]")
                continue
            if not _text(point[0], default=""):
                problems.append(f"- {path}[0]={_actual_value(point[0])} 缺少日期")
            value_problem = _number_problem(point[1])
            if value_problem:
                problems.append(
                    f"- {path}[1]={_actual_value(point[1])} {value_problem}；"
                    "请删除无有效数值的趋势点，不得转为 0。"
                    "有效点不足 2 个时将 series 设为 []"
                )

        raw_ref = item.get("reference")
        if raw_ref is None:
            raw_ref = [0, 999]
        if not isinstance(raw_ref, (list, tuple)) or len(raw_ref) != 2:
            problems.append(
                f"- series[{index}].reference={_actual_value(raw_ref)} 必须是 [lower, upper]"
            )
            continue
        ref: list[float] = []
        for ref_index, raw_value in enumerate(raw_ref):
            value_problem = _number_problem(raw_value)
            if value_problem:
                problems.append(
                    f"- series[{index}].reference[{ref_index}]"
                    f"={_actual_value(raw_value)} {value_problem}"
                )
            else:
                ref.append(float(raw_value))
        if len(ref) == 2 and ref[0] > ref[1]:
            problems.append(
                f"- series[{index}].reference 下限不能大于上限：{_actual_value(raw_ref)}"
            )

    if problems:
        raise BuildError(
            f"facts 校验发现 {len(problems)} 项：\n" + "\n".join(problems)
        )


def _build_risks(soup: BeautifulSoup, data: dict[str, Any], labels: SourceLabels) -> None:
    container = soup.select_one("#view-overview .risks")
    if container is None:
        raise BuildError("模板缺少 .risks")
    container.clear()
    risks = _list_field(data, "risks")
    for index, item in enumerate(risks, 1):
        if not isinstance(item, dict):
            raise BuildError(f"risks[{index - 1}] 必须是对象")
        level = str(item["level"]).strip()
        article = _new_tag(soup, "article", class_names=["risk", level])
        header = _new_tag(soup, "header", class_names=["risk-top"])
        header.append(_new_tag(soup, "span", class_names=["risk-no"], text=f"{index:02d}"))
        header.append(
            _new_tag(
                soup,
                "span",
                class_names=["risk-tag"],
                text={"d": "关注", "w": "重点", "o": "观察"}[level],
            )
        )
        facts = item.get("facts")
        if facts is None:
            facts = []
        if not isinstance(facts, list):
            raise BuildError(f"risks[{index - 1}].facts 必须是数组")
        header.append(_new_tag(soup, "span", class_names=["risk-cnt"], text=f"{len(facts)} 条事实"))
        article.append(header)
        article.append(_new_tag(soup, "h3", class_names=["risk-t"], text=_text(item.get("title"))))
        dl = _new_tag(soup, "dl", class_names=["risk-facts"])
        for fact in facts:
            row = _new_tag(soup, "div")
            row.append(_new_tag(soup, "dt", text=_text(fact.get("label"), default="事实")))
            dd = _new_tag(soup, "dd", text=_text(fact.get("text")))
            source_id = fact.get("source_id")
            if source_id:
                dd.append(_new_tag(soup, "small", text=f"（{labels.name(source_id)}）"))
            row.append(dd)
            dl.append(row)
        article.append(dl)
        evidence = item.get("evidence")
        if evidence is None:
            evidence = []
        if not isinstance(evidence, list):
            raise BuildError(f"risks[{index - 1}].evidence 必须是数组")
        if evidence:
            ul = _new_tag(soup, "ul", class_names=["evi"])
            for ev in evidence:
                ul.append(_new_tag(soup, "li", text=_text(ev)))
            article.append(ul)
        container.append(article)
    if not risks:
        note = _new_tag(soup, "article", class_names=["risk", "o"])
        note.append(_new_tag(soup, "h3", class_names=["risk-t"], text="未形成风险判断"))
        note.append(
            _new_tag(soup, "p", text="现有资料不足以形成风险卡；缺失与待确认事项见综合解读。")
        )
        container.append(note)


def _build_metrics(
    soup: BeautifulSoup, data: dict[str, Any], labels: SourceLabels
) -> list[dict[str, Any]]:
    container = soup.select_one("#view-overview ul.metrics")
    if container is None:
        raise BuildError("模板缺少指标卡容器")
    container.clear()
    metrics = _list_field(data, "metrics")
    if not metrics:
        li = _new_tag(soup, "li", class_names=["metric"])
        body = _new_tag(soup, "div", class_names=["m-body"])
        top = _new_tag(soup, "div", class_names=["m-top"])
        top.append(_new_tag(soup, "span", class_names=["m-name"], text="未提供可整理的检验指标"))
        top.append(_new_tag(soup, "span", class_names=["m-src"], text="待确认"))
        body.append(top)
        body.append(
            _new_tag(
                soup,
                "p",
                class_names=["m-sub"],
                text="未提供的检查不视为正常；补充报告后再生成指标卡与趋势。",
            )
        )
        li.append(body)
        container.append(li)
    for index, item in enumerate(metrics):
        if not isinstance(item, dict):
            raise BuildError(f"metrics[{index}] 必须是对象")
        flag = _text(item.get("flag"), default="")
        value_class = (
            "v w"
            if flag in {"up", "low", "down", "↓", "↑", "warn", "w"}
            else ("v d" if flag in {"critical", "panic", "d"} else "v")
        )
        li = _new_tag(soup, "li", class_names=["metric"])
        body = _new_tag(soup, "div", class_names=["m-body"])
        top = _new_tag(soup, "div", class_names=["m-top"])
        top.append(_new_tag(soup, "span", class_names=["m-name"], text=_text(item.get("name"))))
        metric_source = item.get("source_id")
        top.append(
            _new_tag(
                soup,
                "span",
                class_names=["m-src"],
                text=labels.name(metric_source) if metric_source else "资料",
            )
        )
        body.append(top)
        value_p = _new_tag(soup, "p", class_names=["m-val"])
        value_p.append(
            _new_tag(soup, "span", class_names=value_class.split(), text=_text(item.get("value")))
        )
        unit = _text(item.get("unit"), default="")
        if unit:
            value_p.append(_new_tag(soup, "span", class_names=["u"], text=unit))
        body.append(value_p)
        sub = _text(item.get("sub"), default="")
        if sub:
            body.append(_new_tag(soup, "p", class_names=["m-sub"], text=sub))
        li.append(body)
        foot = _new_tag(soup, "div", class_names=["m-foot"])
        foot.append(_new_tag(soup, "span", text=_text(item.get("reference"), default="参考待确认")))
        foot.append(
            _new_tag(soup, "span", text=_text(item.get("observed_at"), default="日期待确认"))
        )
        li.append(foot)
        container.append(li)
    return metrics


def _build_reads(soup: BeautifulSoup, data: dict[str, Any], labels: SourceLabels) -> None:
    body = soup.select_one("#readBody")
    if body is None:
        raise BuildError("模板缺少 #readBody")
    body.clear()
    reads = _list_field(data, "reads")
    conflicts = _list_field(data, "conflicts")
    missing = _list_field(data, "missing_items")
    sources = _list_field(data, "sources")
    for index, item in enumerate(reads):
        if not isinstance(item, dict):
            raise BuildError(f"reads[{index}] 必须是对象")
        p = _new_tag(soup, "p", class_names=["rd"])
        p.append(
            _new_tag(
                soup, "span", class_names=["rd-k"], text=_text(item.get("label"), default="说明")
            )
        )
        read_text = _text(item.get("text"))
        read_label = _text(item.get("label"), default="")
        read_subject = read_label + read_text
        if "住院" in read_subject and any(
            marker in read_subject for marker in ("推算", "首尾同计", "按手术日", "按出院日")
        ):
            raise BuildError(
                f"reads[{index}] 含住院天数推算；缺少明确入院日期或原文天数时，"
                "请删除推算并写入 missing_items，不得用手术/出院日期替代入院日期"
            )
        p.append(_new_tag(soup, "span", class_names=["rd-v"], text=read_text))
        read_source = item.get("source_id")
        if read_source:
            p.append(_new_tag(soup, "small", text=f"（{labels.name(read_source)}）"))
        body.append(p)
    for index, conflict in enumerate(conflicts):
        if not isinstance(conflict, dict):
            raise BuildError(f"conflicts[{index}] 必须是对象")
        values = conflict.get("values")
        if not isinstance(values, list) or len(values) < 2:
            raise BuildError(f"conflicts[{index}].values 至少需要两个并列值")
        gap_markers = (
            "未提供", "未读取", "未给出", "未纳入", "待确认", "无法确认", "内容未知",
            "缺乏原文", "无病理或影像原文支持",
        )
        if all(
            any(marker in _text(value) for marker in gap_markers)
            for value in values
        ):
            raise BuildError(
                f"conflicts[{index}] 的所有值都是资料缺口，不是两个不同的原文说法；"
                "请移入 missing_items，不要把缺失/不可读登记为冲突"
            )
        text = "；".join(
            f"{_text(conflict.get('field'))}："
            + " / ".join(_text(value) for value in values)
            for conflict in [conflict]
        )
        source_ids = conflict.get("sources")
        if source_ids is None:
            source_ids = []
        if not isinstance(source_ids, list):
            raise BuildError(f"conflicts[{index}].sources 必须是数组")
        if source_ids:
            text += "（来源：" + "、".join(labels.name(source_id) for source_id in source_ids) + "）"
        p = _new_tag(soup, "p", class_names=["rd"])
        p.append(_new_tag(soup, "span", class_names=["rd-k"], text="原文冲突"))
        p.append(
            _new_tag(
                soup, "span", class_names=["rd-v"], text=text + "。以上并列保留，待原始文书确认。"
            )
        )
        body.append(p)
    if missing:
        if not all(isinstance(item, (str, int, float)) for item in missing):
            raise BuildError("missing_items 必须是字符串或数字数组")
        p = _new_tag(soup, "p", class_names=["rd"])
        p.append(_new_tag(soup, "span", class_names=["rd-k"], text="未纳入资料"))
        p.append(
            _new_tag(soup, "span", class_names=["rd-v"], text="；".join(str(x) for x in missing))
        )
        body.append(p)
    if sources:
        p = _new_tag(soup, "p", class_names=["rd"])
        p.append(_new_tag(soup, "span", class_names=["rd-k"], text="来源清单"))
        p.append(_new_tag(soup, "span", class_names=["rd-v"], text=labels.ledger(sources)))
        body.append(p)
    if not reads and not conflicts and not missing and not sources:
        p = _new_tag(soup, "p", class_names=["rd"])
        p.append(_new_tag(soup, "span", class_names=["rd-k"], text="资料范围"))
        p.append(
            _new_tag(
                soup,
                "span",
                class_names=["rd-v"],
                text="仅整理本次提供内容；未提供的病史、检查和用药均待确认，不作正常或阴性推断。",
            )
        )
        body.append(p)


def _timeline_row(
    soup: BeautifulSoup,
    item: dict[str, Any],
    labels: SourceLabels,
    *,
    same: bool = False,
) -> Tag:
    classes = ["tl-row"] + (["cur"] if item.get("current") else []) + (["same"] if same else [])
    row = _new_tag(soup, "div", class_names=classes)
    row["data-t"] = _text(item.get("type"), default="诊疗")
    date = _new_tag(soup, "div", class_names=["tl-date"])
    raw_date = _text(item.get("date"), default=PENDING)
    date.append(
        _new_tag(
            soup, "em", text=raw_date[5:] if re.match(r"\d{4}-\d{2}-\d{2}", raw_date) else raw_date
        )
    )
    date.append(_new_tag(soup, "span", text=_text(item.get("weekday"), default="")))
    row.append(date)
    dot = _new_tag(soup, "div", class_names=["tl-dot"])
    dot.append(_new_tag(soup, "i"))
    row.append(dot)
    content = _new_tag(soup, "div")
    title = _new_tag(soup, "p", class_names=["tl-t"])
    title.string = _text(item.get("title"))
    tag = _new_tag(soup, "span", class_names=["tag", "brand"], text=row["data-t"])
    title.append(" ")
    title.append(tag)
    content.append(title)
    content.append(_new_tag(soup, "p", class_names=["tl-d"], text=_text(item.get("text"))))
    sources = item.get("sources") or ([item["source_id"]] if item.get("source_id") else [])
    if sources:
        ul = _new_tag(soup, "ul", class_names=["tl-e"])
        for source in sources:
            ul.append(_new_tag(soup, "li", text=labels.name(source)))
        content.append(ul)
    row.append(content)
    return row


def _build_timeline(
    soup: BeautifulSoup, data: dict[str, Any], labels: SourceLabels
) -> list[dict[str, Any]]:
    raw_events = _list_field(data, "timeline")
    allowed_types = set(TIMELINE_TYPES)
    for index, event in enumerate(raw_events):
        if not isinstance(event, dict):
            raise BuildError(f"timeline[{index}] 必须是对象")
        event_type = _text(event.get("type"), default="诊疗")
        if event_type not in allowed_types:
            raise BuildError(
                f"timeline[{index}].type={event_type} 不受支持；可选：{'/'.join(TIMELINE_TYPES)}"
            )
        sources = event.get("sources")
        if sources is not None and not isinstance(sources, list):
            raise BuildError(f"timeline[{index}].sources 必须是数组")
        title = _text(event.get("title"), default="")
        text = _text(event.get("text"), default="")
        gap_title = "待确认" in title or "未提供" in title or "未读取" in title
        missing_detail = any(marker in text for marker in ("未提供", "未纳入", "未读取"))
        if gap_title and missing_detail:
            raise BuildError(
                f"timeline[{index}] 是资料缺口而非实际事件："
                "请移入 missing_items，不要套用报告日期生成病理/用药/检查事件"
            )
        if event_type in {"病理", "用药"} and "按常规" in text:
            raise BuildError(
                f"timeline[{index}] 含无原文依据的常规流程补写（“按常规”）："
                "送检、用药、执行和监测事件必须有明确原文依据，否则移入 missing_items"
            )
    events = [dict(event) for event in raw_events]
    events.sort(key=lambda e: _text(e.get("date"), default=""), reverse=True)
    current_seen = False
    previous_date = ""
    for event in events:
        if event.get("current"):
            if current_seen:
                event["current"] = False
            current_seen = True
        event["_same"] = bool(previous_date and event.get("date") == previous_date)
        previous_date = _text(event.get("date"), default="")
    full = soup.select_one("#view-timeline .timeline")
    if full is None:
        raise BuildError("模板缺少全病程时间轴")
    full.clear()
    for event in events:
        full.append(_timeline_row(soup, event, labels, same=bool(event["_same"])))
    # 预览容器是 #h-tl-prev 所在 section 内的 .timeline（标题与 .card 是兄弟节点，
    # 不能用 find_parent("div.card")——标题的祖先里没有 .card，旧逻辑因此静默跳过，
    # 导致空白骨架的「待确认」占位行原样残留）。
    preview_section = soup.select_one("#view-overview section[aria-labelledby='h-tl-prev']")
    if preview_section is None:
        preview_heading = soup.select_one("#h-tl-prev")
        preview_section = preview_heading.find_parent("section") if preview_heading else None
    if preview_section is None:
        raise BuildError("模板缺少概览时间轴预览区块（#h-tl-prev）")
    preview_container = preview_section.select_one(".timeline")
    if preview_container is None:
        raise BuildError("概览时间轴预览区块缺少 .timeline 容器")
    preview_container.clear()
    for event in events[:4]:
        preview_container.append(_timeline_row(soup, event, labels, same=bool(event["_same"])))
    counts = Counter(_text(e.get("type"), default="诊疗") for e in events)
    if "all" not in counts:
        counts["all"] = len(events)
    for chip in soup.select("#tlFilter .fchip"):
        kind = chip.get("data-t")
        count = len(events) if kind == "all" else counts.get(kind, 0)
        badge = chip.select_one(".c")
        if badge is not None:
            badge.string = f"({count})"
    sr_count = soup.select_one("#tlCount")
    if sr_count is not None:
        sr_count.string = f"当前显示 {len(events)} 条"
    for tab in soup.select(".tab[data-view='timeline'] .c"):
        tab.string = str(len(events))
    return events


def _build_series(soup: BeautifulSoup, data: dict[str, Any]) -> int:
    series = _list_field(data, "series")
    valid_series: list[tuple[dict[str, Any], list[list[object]], list[float]]] = []
    for index, item in enumerate(series):
        if not isinstance(item, dict):
            raise BuildError(f"series[{index}] 必须是对象")
        raw_points = item.get("points")
        if raw_points is None:
            raw_points = []
        if not isinstance(raw_points, list):
            raise BuildError(f"series[{index}].points 必须是数组")
        if len(raw_points) < 2:
            continue
        points: list[list[object]] = []
        for point_index, point in enumerate(raw_points):
            value = _finite_number(point[1], f"series[{index}].points[{point_index}][1]")
            points.append([_text(point[0], default=""), value])
        raw_ref = item.get("reference")
        if raw_ref is None:
            raw_ref = [0, 999]
        ref = [
            _finite_number(raw_ref[0], f"series[{index}].reference[0]"),
            _finite_number(raw_ref[1], f"series[{index}].reference[1]"),
        ]
        valid_series.append((item, points, ref))
    payload = []
    for item, points, ref in valid_series:
        fields = {
            "t": _text(item.get("name")),
            "sub": _text(item.get("sub"), default=""),
            "u": _text(item.get("unit"), default=""),
            "ref": ref,
            "refLabel": _text(item.get("reference_label"), default="参考待确认"),
            "last": _text(item.get("last"), default=str(points[-1][1])),
            "pts": points,
        }
        payload.append(
            "    {"
            + ", ".join(
                f"{key}:{json.dumps(value, ensure_ascii=False)}"
                for key, value in fields.items()
            )
            + "}"
        )
    if not payload:
        payload.append(
            "    {t:'暂无可绘制趋势', sub:'同一指标至少需要两个同单位、同方法学时间点', "
            "u:'', ref:[0,999], refLabel:'参考待确认', last:'—', pts:[]}"
        )
    script = soup.find("script", string=re.compile(r"var SERIES"))
    if script is None:
        raise BuildError("模板缺少 SERIES 脚本")
    text = script.get_text()
    replacement = "  var SERIES = [\n" + ",\n".join(payload) + "\n  ];"
    new_text, count = re.subn(r"var SERIES\s*=\s*\[[\s\S]*?\];", replacement, text, count=1)
    if count != 1:
        raise BuildError("未能替换 SERIES")
    script.string = new_text
    valid_count = len(valid_series)
    for tab in soup.select(".tab[data-view='trend'] .c"):
        tab.string = str(valid_count)
    _build_trend_reads(soup, valid_series)
    return valid_count


def _build_trend_reads(
    soup: BeautifulSoup, valid_series: list[tuple[dict[str, Any], list[list[object]], list[float]]]
) -> None:
    """趋势判读区在空白骨架里是三行「待确认」占位，构建器没有独立的判读 schema：

    - 没有可绘制序列时整块删除（连同无数据可导出的 CSV 按钮），不留空壳；
    - 有序列时只用已提供的点生成算术事实（首末值、变化方向），不做医学解释。
    """
    block = soup.select_one("#view-trend section[aria-labelledby='h-tr']")
    if block is None:
        return
    if not valid_series:
        block.decompose()
        return
    read_box = block.select_one(".read")
    if read_box is None:
        block.decompose()
        return
    read_box.clear()
    for item, points, _ref in valid_series:
        first_label, first_value = points[0]
        last_label, last_value = points[-1]
        assert isinstance(first_value, float) and isinstance(last_value, float)
        delta = last_value - first_value
        if delta > 0:
            direction = "上升"
        elif delta < 0:
            direction = "下降"
        else:
            direction = "持平"
        unit = _text(item.get("unit"), default="")
        unit_suffix = f" {unit}" if unit else ""
        row = _new_tag(soup, "div", class_names=["rd"])
        row.append(_new_tag(soup, "p", class_names=["rd-k"], text=_text(item.get("name"))))
        summary = (
            f"{len(points)} 个时间点：{first_label} {first_value:g}{unit_suffix} → "
            f"{last_label} {last_value:g}{unit_suffix}，{direction} "
            f"{abs(delta):g}{unit_suffix}。"
        )
        row.append(_new_tag(soup, "p", class_names=["rd-v"], text=summary))
        read_box.append(row)


def _build_medications(
    soup: BeautifulSoup, data: dict[str, Any], labels: SourceLabels
) -> None:
    existing_heading = soup.select_one("#h-med")
    if existing_heading is not None:
        _remove(existing_heading.find_parent("section"))
    medications = _list_field(data, "medications")
    if not medications:
        return
    preview_heading = soup.select_one("#h-tl-prev")
    preview_section = preview_heading.find_parent("section") if preview_heading else None
    if preview_section is None:
        raise BuildError("模板缺少用药区插入位置（时间轴预览 section）")

    section = _new_tag(soup, "section", class_names=["block"])
    section["aria-labelledby"] = "h-med"
    heading_bar = _new_tag(soup, "div", class_names=["sec-h"])
    heading_bar.append(_new_tag(soup, "h2", text="当前用药"))
    heading_bar.h2["id"] = "h-med"  # type: ignore[index]
    section.append(heading_bar)
    groups = _new_tag(soup, "div", class_names=["mgroups"])
    card = _new_tag(soup, "section", class_names=["medcard"])
    header = _new_tag(soup, "div", class_names=["medcard-h"])
    header.append(_new_tag(soup, "h4", text="已提供用药记录"))
    header.append(_new_tag(soup, "span", class_names=["n"], text=f"{len(medications)} 项"))
    card.append(header)
    for index, item in enumerate(medications):
        if not isinstance(item, dict):
            raise BuildError(f"medications[{index}] 必须是对象")
        row = _new_tag(soup, "div", class_names=["medrow"])
        left = _new_tag(soup, "div")
        name_line = _new_tag(soup, "div", class_names=["med-name"])
        name_line.append(_new_tag(soup, "b", text=_text(item.get("name"))))
        status = _text(item.get("status"), default="")
        if status:
            name_line.append(_new_tag(soup, "span", class_names=["tag"], text=status))
        left.append(name_line)
        med_source = item.get("source_id")
        details = [
            part
            for part in (
                _text(item.get("start"), default=""),
                _text(item.get("stop"), default=""),
                labels.name(med_source) if med_source else "",
            )
            if part
        ]
        if details:
            left.append(_new_tag(soup, "p", class_names=["med-sub"], text=" · ".join(details)))
        note = _text(item.get("note"), default="")
        if note:
            left.append(_new_tag(soup, "p", class_names=["med-note"], text=note))
        row.append(left)
        right = _new_tag(soup, "div", class_names=["med-data"])
        for label, key in (("剂量", "dose"), ("频次", "frequency"), ("途径", "route")):
            value = _text(item.get(key), default="待确认")
            right.append(_new_tag(soup, "span", text=f"{label}：{value}"))
        row.append(right)
        card.append(row)
    groups.append(card)
    section.append(groups)
    preview_section.insert_before(section)


FOOTER_TEXT = "内容由 AI 生成，请仔细鉴别。"


def _build_footer(soup: BeautifulSoup) -> None:
    # 页脚只保留统一的 AI 提示句；数据份数与时间范围不进页脚，
    # 时间口径落在时间轴条目、来源清单与 encounter.summary。
    _set_text(soup, "footer.foot p", FOOTER_TEXT)
    dialog_foot = soup.select_one("#mdtDialog .dlg-foot p")
    if dialog_foot is not None:
        dialog_foot.string = FOOTER_TEXT


def build(data: dict[str, Any], output: Path, *, run_check: bool = True) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise BuildError("事实 JSON 顶层必须是对象")
    supported_top_level = {
        "mode", "patient", "encounter", "sources", "risks", "metrics", "reads",
        "timeline", "series", "conflicts", "missing_items", "medications", "pins", "tags",
    }
    supported_nested = {
        "patient": {"name_or_code", "sex", "age"},
        "encounter": {
            "primary_label", "primary_text", "summary", "department", "stage_or_condition",
        },
        "sources": {
            "source_id", "type", "date", "location", "title", "name", "summary",
        },
        "risks": {"level", "title", "facts", "evidence"},
        "facts": {"label", "text", "source_id", "observed_at", "date"},
        "metrics": {
            "name", "value", "unit", "reference", "flag", "observed_at", "source_id", "sub",
        },
        "reads": {"label", "text", "source_id", "observed_at", "date"},
        "timeline": {
            "date", "type", "title", "text", "source_id", "sources", "current", "weekday",
        },
        "series": {"name", "sub", "unit", "reference", "reference_label", "last", "points"},
        "conflicts": {"field", "values", "sources"},
        "medications": {
            "name", "dose", "frequency", "route", "status", "start", "stop", "note",
            "source_id", "observed_at", "date",
        },
        "pins": {"organ", "label"},
    }

    def reject_unknown_fields(value: object, allowed: set[str], path: str) -> None:
        if not isinstance(value, dict):
            return
        unknown_fields = sorted(set(value) - allowed)
        if unknown_fields:
            raise BuildError(
                f"{path} 含构建器不支持的字段：{'、'.join(unknown_fields)}；"
                "请移除或先扩展构建器，避免事实被静默丢弃"
            )

    unknown = sorted(set(data) - supported_top_level)
    if unknown:
        raise BuildError(
            "事实 JSON 含构建器不支持的字段："
            + "、".join(unknown)
            + "；请移除或先扩展构建器，避免事实被静默丢弃"
        )
    for kind in ("patient", "encounter"):
        reject_unknown_fields(data.get(kind), supported_nested[kind], kind)
    for kind in (
        "sources", "risks", "metrics", "reads", "timeline", "series",
        "conflicts", "medications", "pins",
    ):
        for index, item in enumerate(_list_field(data, kind)):
            reject_unknown_fields(item, supported_nested[kind], f"{kind}[{index}]")
    for risk_index, risk in enumerate(_list_field(data, "risks")):
        if isinstance(risk, dict):
            facts = risk.get("facts")
            if facts is None:
                facts = []
            if not isinstance(facts, list):
                raise BuildError(f"risks[{risk_index}].facts 必须是数组")
            for fact_index, fact in enumerate(facts):
                reject_unknown_fields(
                    fact,
                    supported_nested["facts"],
                    f"risks[{risk_index}].facts[{fact_index}]",
                )
    mode = _text(data.get("mode"), default="no-lesion")
    if mode not in {"lesion-map", "no-lesion"}:
        raise BuildError(
            "mode 只能是 lesion-map/no-lesion；"
            "空白模板请直接使用 assets/panoramic-record-blank.html"
        )
    pins = _list_field(data, "pins")
    if mode == "lesion-map" and not pins:
        raise BuildError("lesion-map 至少需要一个 pin；纯检查/非病灶资料请使用 no-lesion")
    if mode == "no-lesion" and pins:
        raise BuildError("no-lesion 不接受 pins；有可定位病灶时改用 lesion-map")
    _preflight_facts(data)
    sources = _require_sources(data)
    source_problems: list[str] = []
    for key in ("risks", "metrics", "reads", "timeline", "conflicts", "medications"):
        source_problems.extend(collect_invalid_source_refs(_list_field(data, key), sources, key))
    if source_problems:
        available = "、".join(sources)
        hint = (
            f"可用的 source_id：{available}"
            if available
            else "可用的 source_id：无；请先在 sources[] 中定义来源后再填写引用"
        )
        raise BuildError(
            f"source_id 校验发现 {len(source_problems)} 项：\n"
            + "\n".join(source_problems)
            + "\n" + hint
        )

    patient = _object_field(data, "patient")
    encounter = _object_field(data, "encounter")
    name = _text(patient.get("name_or_code"))
    sex = _text(patient.get("sex"), default="")
    if sex in {PENDING, "未知", "未提供"}:
        sex = ""
    age = patient.get("age")
    age_text = (
        f"{int(_finite_number(age, 'patient.age'))} 岁"
        if age is not None
        else PENDING
    )
    sex_text = {"male": "男", "female": "女", "": PENDING}[sex]

    soup = BeautifulSoup(BLANK_TEMPLATE.read_text(encoding="utf-8"), "html.parser")
    html_tag = soup.find("html")
    if html_tag is not None:
        html_tag["record-page-mode"] = mode
    _set_text(soup, ".p-name", name)
    _set_text(soup, ".p-meta", f"{sex_text} · {age_text}")
    _set_text(soup, ".dx-k", _text(encounter.get("primary_label"), default="本次检查"))
    _set_text(soup, ".dx-name", _text(encounter.get("primary_text")))
    _set_text(soup, ".dx-sum", _text(encounter.get("summary")))
    stage = _text(encounter.get("stage_or_condition"), default="")
    dxline = soup.select_one(".dx-line > span:first-child")
    dotsep = soup.select_one(".dx-line > .dotsep")
    cycle = soup.select_one(".cycle")
    if stage:
        if dxline is not None:
            dxline.string = stage
    else:
        _remove(dxline)
        _remove(dotsep)
    _remove(cycle)
    tags = soup.select_one("ul.tags")
    if tags is not None:
        tags.clear()
        for index, tag_text in enumerate(_list_field(data, "tags")):
            if not isinstance(tag_text, str):
                raise BuildError(f"tags[{index}] 必须是字符串")
            tags.append(_new_tag(soup, "li", class_names=["tag"], text=tag_text))

    if mode == "no-lesion":
        _remove(soup.select_one("figure.figure-card"))
        split = soup.select_one(".split")
        if split is not None:
            classes = set(split.get("class") or [])
            classes.add("split--single")
            split["class"] = sorted(classes)

    source_items = _list_field(data, "sources")
    labels = SourceLabels(source_items)
    _build_risks(soup, data, labels)
    _build_metrics(soup, data, labels)
    _build_reads(soup, data, labels)
    events = _build_timeline(soup, data, labels)
    _build_series(soup, data)
    _build_medications(soup, data, labels)
    _build_footer(soup)

    title = soup.title
    if title is not None:
        title.string = (
            f"全景病历 · {name} · {_text(encounter.get('department'), default='资料整理')}"
        )
    mdt_body = soup.select_one("#mdtBody")
    if mdt_body is not None:
        mdt_body.clear()
        mdt_body.append(
            _new_tag(soup, "p", text="本页为可溯源病历草稿；冲突、缺失和待确认项见概览与时间轴。")
        )

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(str(soup), encoding="utf-8")

    pin_result = None
    if mode == "lesion-map":
        if sex not in {"male", "female"}:
            raise BuildError("lesion-map 需要 patient.sex=male/female")
        command = [sys.executable, str(PLACE_PINS), "--file", str(output), "--sex", sex]
        for pin in pins:
            organ = _text(pin.get("organ"), default="")
            label = _text(pin.get("label"), default="")
            if not organ or not label:
                raise BuildError("pin 需要 organ 和 label")
            # facts 里的多行标签用 \n 表达；place_pins 只把 <br> 识别为换行，
            # 不转换时字面换行被 HTML 折叠成空格，气泡会挤成一行。
            label = label.replace("\r\n", "\n").replace("\n", "<br>")
            command.extend(["--pin", f"{organ}:{label}"])
        pin_proc = subprocess.run(command, text=True, capture_output=True, check=False)
        pin_result = {
            "returncode": pin_proc.returncode,
            "stdout": pin_proc.stdout,
            "stderr": pin_proc.stderr,
        }
        if pin_proc.returncode:
            raise BuildError("place_pins 失败：" + (pin_proc.stderr or pin_proc.stdout))

    check_result = None
    if run_check:
        proc = subprocess.run(
            [sys.executable, str(CHECKER), str(output), "--quiet"],
            text=True,
            capture_output=True,
            check=False,
        )
        check_result = {
            "returncode": proc.returncode,
            "stdout": proc.stdout,
            "stderr": proc.stderr,
        }
        if proc.returncode:
            raise BuildError("check_output 失败：\n" + proc.stdout + proc.stderr)
    return {"output": str(output), "mode": mode, "pins": pin_result, "check": check_result}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("facts", type=Path, help="页面事实 JSON；不得包含未标明来源的推断")
    parser.add_argument("output", type=Path, help="输出 HTML，建议位于 outbox/")
    parser.add_argument("--no-check", action="store_true", help="仅生成，不运行 check_output.py")
    parser.add_argument("--json", action="store_true", help="输出机器可读结果")
    args = parser.parse_args()
    try:
        data = json.loads(args.facts.read_text(encoding="utf-8"))
        result = build(data, args.output, run_check=not args.no_check)
    except (OSError, json.JSONDecodeError, BuildError) as exc:
        print(f"[BUILD_ERROR] {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    else:
        check = result.get("check") or {}
        print(f"已生成 {result['output']}（mode={result['mode']}）")
        if check:
            print((check.get("stdout") or "").strip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
