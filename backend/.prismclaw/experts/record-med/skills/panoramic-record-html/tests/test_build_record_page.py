from __future__ import annotations

import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

SKILL = Path(__file__).resolve().parent.parent
SCRIPTS = SKILL / "scripts"
sys.path.insert(0, str(SCRIPTS))

from build_record_page import BuildError, build  # noqa: E402


def _facts(mode: str = "no-lesion") -> dict:
    data = {
        "mode": mode,
        "patient": {"name_or_code": "测试患者", "sex": "female", "age": 58},
        "encounter": {
            "primary_label": "本次检查",
            "primary_text": "测试摘要",
            "summary": "仅用于结构回归",
        },
        "sources": [{"source_id": "S1", "type": "检验单", "date": "2026-11-08"}],
        "risks": [],
        "metrics": [
            {
                "name": "WBC",
                "value": "12.4",
                "unit": "×10^9/L",
                "reference": "参考 3.5-9.5",
                "flag": "up",
                "observed_at": "2026-11-08",
                "source_id": "S1",
            }
        ],
        "reads": [{"label": "范围", "text": "仅测试输入"}],
        "timeline": [
            {
                "date": "2026-11-08",
                "type": "检验",
                "title": "检验",
                "text": "WBC 12.4",
                "source_id": "S1",
                "current": True,
            }
        ],
        "series": [],
        "conflicts": [],
        "missing_items": [],
        "medications": [],
    }
    if mode == "lesion-map":
        data["pins"] = [{"organ": "stomach", "label": "测试病灶"}]
    return data


def test_no_lesion_build_has_no_demo_or_layout_failures(tmp_path: Path) -> None:
    result = build(_facts(), tmp_path / "lab.html")
    html = (tmp_path / "lab.html").read_text(encoding="utf-8")
    assert result["check"]["returncode"] == 0
    assert 'record-page-mode="no-lesion"' in html
    assert 'class="split split--single"' in html
    assert re.search(
        r"\.split--single\s*\{[^}]*grid-template-columns\s*:\s*minmax\(0,1fr\)",
        html,
    )
    assert '<figure class="figure-card"' not in html
    assert 'figure-card" data-sex' not in html
    assert "李国栋" not in html
    assert "右肺下叶鳞状细胞癌" not in html


def test_lesion_build_uses_anchor_and_passes_checker(tmp_path: Path) -> None:
    result = build(_facts("lesion-map"), tmp_path / "lesion.html")
    html = (tmp_path / "lesion.html").read_text(encoding="utf-8")
    assert result["check"]["returncode"] == 0
    assert 'data-organ="stomach"' in html
    assert 'record-page-mode="lesion-map"' in html


def test_missing_metric_gets_explicit_placeholder(tmp_path: Path) -> None:
    data = _facts()
    data["metrics"] = []
    result = build(data, tmp_path / "missing.html")
    assert result["check"]["returncode"] == 0
    assert "未提供可整理的检验指标" in (tmp_path / "missing.html").read_text(encoding="utf-8")


def test_unknown_source_is_rejected_before_write(tmp_path: Path) -> None:
    data = _facts()
    data["metrics"][0]["source_id"] = "UNKNOWN"
    with pytest.raises(BuildError, match="不存在的 source_id"):
        build(data, tmp_path / "bad-source.html", run_check=False)
    assert not (tmp_path / "bad-source.html").exists()


def test_no_lesion_rejects_pins(tmp_path: Path) -> None:
    data = _facts()
    data["pins"] = [{"organ": "stomach", "label": "不应出现"}]
    with pytest.raises(BuildError, match="no-lesion 不接受 pins"):
        build(data, tmp_path / "bad-mode.html", run_check=False)


def test_checker_rejects_no_lesion_with_empty_figure(tmp_path: Path) -> None:
    output = tmp_path / "empty-figure.html"
    build(_facts(), output, run_check=False)
    html = output.read_text(encoding="utf-8")
    # Reinsert a figure card shell while retaining the no-lesion declaration.
    from bs4 import BeautifulSoup

    template = BeautifulSoup(
        (SKILL / "assets" / "panoramic-record-blank.html").read_text(encoding="utf-8"),
        "html.parser",
    )
    figure = template.select_one("figure.figure-card")
    page = BeautifulSoup(html, "html.parser")
    split = page.select_one(".split")
    assert figure is not None and split is not None
    split.insert(0, figure)
    output.write_text(str(page), encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / "check_output.py"), str(output), "--quiet"],
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 1
    assert "no-lesion" in proc.stdout


def test_fact_schema_is_json_serializable(tmp_path: Path) -> None:
    path = tmp_path / "facts.json"
    path.write_text(json.dumps(_facts(), ensure_ascii=False), encoding="utf-8")
    assert json.loads(path.read_text(encoding="utf-8"))["mode"] == "no-lesion"


def test_unknown_top_level_field_is_rejected_before_write(tmp_path: Path) -> None:
    data = _facts()
    data["treatment_lines"] = ["不应被静默丢弃"]
    output = tmp_path / "unknown-field.html"
    with pytest.raises(BuildError, match="不支持的字段"):
        build(data, output, run_check=False)
    assert not output.exists()


def test_nested_risk_source_is_validated(tmp_path: Path) -> None:
    data = _facts()
    data["risks"] = [
        {
            "level": "d",
            "title": "危急值",
            "facts": [{"label": "血钾", "text": "6.8 mmol/L", "source_id": "MISSING"}],
        }
    ]
    with pytest.raises(BuildError, match="risks\\[0\\]\\.facts\\[0\\]\\.source_id"):
        build(data, tmp_path / "bad-risk-source.html", run_check=False)


def test_two_missing_descriptions_are_not_a_source_conflict(tmp_path: Path) -> None:
    data = _facts()
    data["conflicts"] = [
        {
            "field": "病理结果",
            "values": ["出院记录未给出", "病理 PDF 未读取，内容未提供"],
            "sources": ["S1"],
        }
    ]
    with pytest.raises(BuildError, match="所有值都是资料缺口"):
        build(data, tmp_path / "gap-conflict.html", run_check=False)


def test_conflict_sources_and_medications_are_rendered(tmp_path: Path) -> None:
    data = _facts()
    data["conflicts"] = [
        {
            "field": "手术日期",
            "values": ["2026-03-06", "2026-03-07"],
            "sources": ["S1"],
        }
    ]
    data["medications"] = [
        {
            "name": "测试用药",
            "dose": "5 mg",
            "frequency": "每日一次",
            "route": "口服",
            "status": "原文照录",
            "source_id": "S1",
        }
    ]
    output = tmp_path / "conflict-med.html"
    result = build(data, output)
    html = output.read_text(encoding="utf-8")
    assert result["check"]["returncode"] == 0
    assert "2026-03-06 / 2026-03-07" in html
    assert "来源：S1" in html
    assert "测试用药" in html
    assert "剂量：5 mg" in html
    assert "频次：每日一次" in html
    assert "途径：口服" in html


def test_missing_pathology_is_not_a_fabricated_timeline_event(tmp_path: Path) -> None:
    data = _facts()
    data["timeline"].append(
        {
            "date": "2026-11-08",
            "type": "病理",
            "title": "病理结果待确认",
            "text": "本次资料未提供病理报告，pTNM 待确认。",
            "source_id": "S1",
        }
    )
    with pytest.raises(BuildError, match="资料缺口而非实际事件"):
        build(data, tmp_path / "gap-event.html", run_check=False)


def test_inferred_length_of_stay_is_rejected_but_reported_value_is_kept(
    tmp_path: Path,
) -> None:
    data = _facts()
    data["reads"] = [
        {
            "label": "住院天数",
            "text": "按 2026-06-04 至 2026-06-07 首尾同计为 4 天，属推算口径。",
            "source_id": "S1",
        }
    ]
    with pytest.raises(BuildError, match="住院天数推算"):
        build(data, tmp_path / "inferred-los.html", run_check=False)

    data["reads"] = [{"label": "住院天数", "text": "出院记录原文写住院 3 天。", "source_id": "S1"}]
    result = build(data, tmp_path / "reported-los.html")
    assert result["check"]["returncode"] == 0


def test_routine_pathology_assumption_is_rejected(tmp_path: Path) -> None:
    data = _facts()
    data["timeline"].append(
        {
            "date": "2026-11-08",
            "type": "病理",
            "title": "胆囊标本送病理检查",
            "text": "切除标本按常规送病理；病理号与报告内容未提供。",
            "source_id": "S1",
        }
    )
    with pytest.raises(BuildError, match="常规流程补写"):
        build(data, tmp_path / "routine-pathology.html", run_check=False)


def test_real_event_with_pending_detail_is_not_rejected(tmp_path: Path) -> None:
    data = _facts()
    data["timeline"][0]["title"] = "出院记录摘要"
    data["timeline"][0]["text"] = "出院时无发热；出院医嘱未提供。"
    result = build(data, tmp_path / "real-event.html")
    assert result["check"]["returncode"] == 0


def test_checker_rejects_missing_single_column_css_rule(tmp_path: Path) -> None:
    output = tmp_path / "missing-css.html"
    build(_facts(), output, run_check=False)
    css = output.read_text(encoding="utf-8")
    css = re.sub(r"\.split--single\{[^}]*\}", "", css, count=1)
    output.write_text(css, encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / "check_output.py"), str(output), "--quiet"],
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 1
    assert "单列 CSS" in proc.stdout


def test_checker_rejects_split_class_on_wrong_element(tmp_path: Path) -> None:
    output = tmp_path / "wrong-class.html"
    build(_facts(), output, run_check=False)
    html = output.read_text(encoding="utf-8")
    html = html.replace('class="split split--single"', 'class="split"', 1)
    html = html.replace("<body", '<body data-layout="split--single"', 1)
    output.write_text(html, encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(SCRIPTS / "check_output.py"), str(output), "--quiet"],
        text=True,
        capture_output=True,
        check=False,
    )
    assert proc.returncode == 1
    assert "实际 .split 元素" in proc.stdout


def test_invalid_risk_level_reports_path_value_and_allowed_values(tmp_path: Path) -> None:
    data = _facts()
    data["risks"] = [{"level": "i", "title": "治疗进展", "facts": []}]
    output = tmp_path / "invalid-risk-level.html"

    with pytest.raises(BuildError) as exc_info:
        build(data, output, run_check=False)

    message = str(exc_info.value)
    assert 'risks[0].level="i"' in message
    assert "d=关注、w=重点、o=观察" in message
    assert not output.exists()


def test_nonnumeric_series_point_reports_path_and_removal_instruction(
    tmp_path: Path,
) -> None:
    data = _facts()
    data["series"] = [{
        "name": "CEA",
        "unit": "ng/mL",
        "reference": [0, 5],
        "points": [["03-18", "待确认"], ["05-06", 1805.1]],
    }]
    output = tmp_path / "invalid-series-point.html"

    with pytest.raises(BuildError) as exc_info:
        build(data, output, run_check=False)

    message = str(exc_info.value)
    assert 'series[0].points[0][1]="待确认"' in message
    assert "删除无有效数值的趋势点" in message
    assert "不得转为 0" in message
    assert not output.exists()


def test_short_series_with_invalid_point_is_not_silently_skipped(tmp_path: Path) -> None:
    data = _facts()
    data["series"] = [{
        "name": "CEA",
        "points": [["03-18", "待确认"]],
    }]

    with pytest.raises(BuildError, match="series\\[0\\]\\.points\\[0\\]\\[1\\]"):
        build(data, tmp_path / "short-invalid-series.html", run_check=False)


def test_facts_preflight_reports_risk_and_series_errors_together(tmp_path: Path) -> None:
    data = _facts()
    data["risks"] = [{"level": "i", "title": "治疗进展", "facts": []}]
    data["series"] = [{
        "name": "CEA",
        "reference": [0, 5],
        "points": [["03-18", "待确认"], ["05-06", 1805.1], ["06-05", 2680.3]],
    }]
    output = tmp_path / "multiple-invalid-facts.html"

    with pytest.raises(BuildError) as exc_info:
        build(data, output, run_check=False)

    message = str(exc_info.value)
    assert "facts 校验发现 2 项" in message
    assert "risks[0].level" in message
    assert "series[0].points[0][1]" in message
    assert not output.exists()


def test_unknown_age_uses_numeric_field_guidance(tmp_path: Path) -> None:
    data = _facts()
    data["patient"]["age"] = "待确认"

    with pytest.raises(BuildError) as exc_info:
        build(data, tmp_path / "invalid-age.html", run_check=False)

    message = str(exc_info.value)
    assert 'patient.age="待确认"' in message
    assert "未知时省略或设为 null" in message


def test_skill_minimal_facts_example_is_buildable(tmp_path: Path) -> None:
    skill_text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    match = re.search(r"最小事实结构.*?```json\n(.*?)\n```", skill_text, re.S)
    assert match is not None
    data = json.loads(match.group(1))

    result = build(data, tmp_path / "skill-example.html")

    assert result["check"]["returncode"] == 0
    html = (tmp_path / "skill-example.html").read_text(encoding="utf-8")
    assert "2026-11-08" in html
    assert "可选；" not in html
    assert "可选变化" not in html


def test_unknown_patient_values_and_valid_single_point_series_are_allowed(
    tmp_path: Path,
) -> None:
    data = _facts()
    data["patient"] = {"name_or_code": "患者A", "sex": "待确认", "age": None}
    data["series"] = [{
        "name": "CEA",
        "unit": "ng/mL",
        "points": [["05-06", 1805.1]],
    }]

    result = build(data, tmp_path / "unknown-patient-single-point.html")

    assert result["check"]["returncode"] == 0
    html = (tmp_path / "unknown-patient-single-point.html").read_text(encoding="utf-8")
    assert "男 ·" not in html
    assert "女 ·" not in html
    assert "参考待确认" in html


def test_invalid_patient_container_is_reported_before_rendering(tmp_path: Path) -> None:
    data = _facts()
    data["patient"] = "待确认"

    with pytest.raises(BuildError, match="patient=\"待确认\" 必须是对象或省略"):
        build(data, tmp_path / "invalid-patient.html", run_check=False)


def test_false_points_value_is_not_treated_as_missing(tmp_path: Path) -> None:
    data = _facts()
    data["series"] = [{"name": "CEA", "points": False}]

    with pytest.raises(BuildError, match=r"series\[0\]\.points 必须是数组"):
        build(data, tmp_path / "false-points.html", run_check=False)


@pytest.mark.parametrize("level", [None, "", "i"])
def test_risk_level_must_be_explicit_and_valid(tmp_path: Path, level: str | None) -> None:
    data = _facts()
    data["risks"] = [{"title": "治疗进展", "facts": [], "level": level}]

    with pytest.raises(BuildError, match=r"risks\[0\]\.level="):
        build(data, tmp_path / "missing-risk-level.html", run_check=False)


def test_empty_string_age_is_not_an_undocumented_alias_for_unknown(tmp_path: Path) -> None:
    data = _facts()
    data["patient"]["age"] = ""

    with pytest.raises(BuildError, match='patient.age="" 必须是数字'):
        build(data, tmp_path / "empty-age.html", run_check=False)


def test_short_series_still_validates_reference(tmp_path: Path) -> None:
    data = _facts()
    data["series"] = [{
        "name": "CEA",
        "points": [["05-06", 1805.1]],
        "reference": [0, "待确认"],
    }]

    with pytest.raises(BuildError, match=r"series\[0\]\.reference\[1\]=\"待确认\""):
        build(data, tmp_path / "short-invalid-reference.html", run_check=False)


def test_all_dangling_source_refs_are_reported_once(tmp_path: Path) -> None:
    data = _facts()
    data["sources"] = [
        {"source_id": "S1", "type": "检验单", "date": "2026-11-08"},
        {"source_id": "S2", "type": "出院记录", "date": "2026-11-09"},
    ]
    data["metrics"][0]["source_id"] = "S15"
    data["conflicts"] = [
        {"field": "手术日期", "values": ["2026-03-06", "2026-03-07"], "sources": ["S1", "S11"]}
    ]
    data["risks"] = [
        {"level": "w", "title": "测试", "facts": [
            {"label": "引用", "text": "某事实", "source_id": "S9"}
        ]}
    ]

    with pytest.raises(BuildError) as exc:
        build(data, tmp_path / "bad-sources.html", run_check=False)
    message = str(exc.value)
    assert "source_id 校验发现 3 项" in message
    assert "metrics[0].source_id" in message
    assert "conflicts[0].sources[1]" in message
    assert "risks[0].facts[0].source_id" in message
    assert "可用的 source_id：S1、S2" in message
    assert not (tmp_path / "bad-sources.html").exists()


def test_empty_sources_reports_definition_hint(tmp_path: Path) -> None:
    data = _facts()
    data["sources"] = []

    with pytest.raises(BuildError) as exc:
        build(data, tmp_path / "no-sources.html", run_check=False)
    assert "请先在 sources[] 中定义来源" in str(exc.value)
    assert not (tmp_path / "no-sources.html").exists()


def test_non_list_sources_is_reported_without_character_noise(tmp_path: Path) -> None:
    data = _facts()
    data["conflicts"] = [
        {"field": "手术日期", "values": ["2026-03-06", "2026-03-07"], "sources": "S1"}
    ]

    with pytest.raises(BuildError) as exc:
        build(data, tmp_path / "bad-shape.html", run_check=False)
    message = str(exc.value)
    assert "conflicts[0].sources 必须是 source_id 数组" in message
    assert "引用了不存在的 source_id" not in message
    assert not (tmp_path / "bad-shape.html").exists()
