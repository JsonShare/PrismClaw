"""病例讨论单 v1：窄 schema、状态语义、IR 与受限布局测试。"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from prismclaw.engine.document.export.compile import compile_document
from prismclaw.engine.document.export.model import (
    Break,
    Paragraph,
    Run,
    Table,
    parse_document,
)
from prismclaw.engine.document.export.theme import LIGHT
from prismclaw.engine.document.export.verify import verify_docx
from prismclaw.engine.toolkit.office.discussion_sheet import (
    CASE_TOPICS,
    DEFAULT_MAX_CANDIDATES,
    DiscussionSheetValidationError,
    build_export_document,
    parse_discussion_sheet,
)

JSON = dict[str, Any]


def candidate(index: int = 0, **overrides: Any) -> JSON:
    value: JSON = {
        "name": f"候选病因{index + 1}",
        "supporting_clues": f"支持线索{index + 1}",
        "evidence_gaps": f"证据缺口{index + 1}",
        "next_tests": f"下一步检查{index + 1}",
    }
    value.update(overrides)
    return value


def fact(topic: str, status: str = "reported", text: str | None = None) -> JSON:
    if text is None and status != "not_provided":
        text = f"{topic} 原始记录"
    return {"topic": topic, "status": status, "text": text}


def payload(count: int = 1) -> JSON:
    return {
        "schema_version": 1,
        "case_summary": [fact("chief_complaint", text="发热三天")],
        "candidates": [candidate(index) for index in range(count)],
    }


def paragraph_text(paragraph: Paragraph) -> str:
    return "".join(part.text for part in paragraph.parts if hasattr(part, "text"))


def tables(document: Any) -> Iterator[Table]:
    return (block for block in document.blocks if isinstance(block, Table))


def test_tool_json_schema_is_generated_from_strict_input_model() -> None:
    from prismclaw.engine.toolkit.office.submit_discussion_sheet import (
        SubmitDiscussionSheetTool,
    )

    schema = SubmitDiscussionSheetTool.parameters
    assert schema["additionalProperties"] is False
    assert schema["required"] == ["case_summary", "candidates"]
    assert schema["properties"]["candidates"]["maxItems"] == 6
    assert schema["properties"]["candidates"]["minItems"] == 1

    fact = schema["$defs"]["CaseFact"]
    assert fact["required"] == ["topic", "status"]
    assert set(fact["properties"]["status"]["enum"]) == {
        "reported",
        "negative",
        "not_provided",
        "unknown",
    }
    assert fact["additionalProperties"] is False
    candidate = schema["$defs"]["Candidate"]
    assert candidate["required"] == [
        "name",
        "supporting_clues",
        "evidence_gaps",
        "next_tests",
    ]
    assert candidate["properties"]["name"]["maxLength"] == 40
    assert candidate["properties"]["supporting_clues"]["maxLength"] == 120


def test_six_candidates_map_to_complete_discussion_ir():
    data = payload(6)
    data["case_summary"] = [
        fact("chief_complaint", text="发热、咳嗽三天"),
        fact("course", text="第三天出现气促"),
        fact("temperature", "negative", "否认高热，体温记录待核"),
        fact("associated_symptoms", text="咳嗽伴少量白痰"),
        fact("epidemiology", "unknown", "疫区接触史未知，待核实"),
        fact("prior_tests", "not_provided"),
        fact("treatment_response", text="补液后无明显改善"),
        fact("negative_findings", "negative", "未闻及湿性啰音"),
        fact("unknowns", "unknown", "病原学结果未知"),
    ]
    data["discussion_notes"] = "请先复核原始检验与影像。"
    data["candidates"][0]["source_refs"] = ["病历第2页", "检验单A"]

    document = build_export_document(data)

    assert [block for block in document.blocks if isinstance(block, Table)]
    candidate_table, notes_table = list(tables(document))
    assert candidate_table.layout == "discussion_candidates"
    assert len(candidate_table.rows) == 7
    assert [cell.paragraphs[0].parts[0].text for cell in candidate_table.rows[0].cells] == [
        "候选病因",
        "支持线索",
        "证据缺口",
        "下一步检查",
    ]
    assert paragraph_text(candidate_table.rows[1].cells[0].paragraphs[0]) == "1. 候选病因1"
    assert all(cell.header for cell in candidate_table.rows[0].cells)
    assert len(candidate_table.rows[1].cells) == 4
    assert "来源：病历第2页；检验单A" in paragraph_text(
        candidate_table.rows[1].cells[0].paragraphs[1]
    )
    assert notes_table.layout == "discussion_notes"
    assert len(notes_table.rows) == 3
    assert all(len(row.cells) == 1 for row in notes_table.rows)
    assert all(paragraph_text(row.cells[0].paragraphs[0]) == "" for row in notes_table.rows)

    texts = [paragraph_text(block) for block in document.blocks if isinstance(block, Paragraph)]
    joined = "\n".join(texts)
    assert "病例讨论单" in texts[0]
    # 章节标题是固定的干净中文，不允许把验收随机锚点等内部标记渲染进交付物。
    assert texts.count("候选病因") == 1
    assert texts.count("讨论意见") == 1
    assert not any("讨论意见区结束" in text for text in texts)
    assert "请先复核原始检验与影像。" in joined
    assert "疫区接触史未知，待核实" in joined
    assert "病原学结果未知" in joined
    assert "既往检查（未提供）：未提供具体内容" in joined
    assert "阴性发现（阴性）：未闻及湿性啰音" in joined
    assert "病例分析草稿，待执业医师结合原始资料复核" == document.footer
    assert {topic for topic, _ in CASE_TOPICS} == {
        "chief_complaint",
        "course",
        "temperature",
        "associated_symptoms",
        "epidemiology",
        "prior_tests",
        "treatment_response",
        "negative_findings",
        "unknowns",
    }


def test_unknown_and_omitted_facts_never_become_negative_or_normal():
    document = build_export_document(
        {
            "case_summary": [fact("epidemiology", "unknown", "接触史不明")],
            "candidates": [candidate()],
        }
    )
    summary_paragraphs = [
        paragraph_text(block)
        for block in document.blocks
        if isinstance(block, Paragraph) and block.style == "discussion_compact"
    ]
    summary = "\n".join(summary_paragraphs)
    epidemiology = next(text for text in summary_paragraphs if "流行病学" in text)
    assert "流行病学（未知，待核实）：接触史不明" in epidemiology
    assert "主诉（未提供）：未提供具体内容" in summary
    assert "既往检查（未提供）：未提供具体内容" in summary
    assert "阴性发现（未提供）：未提供具体内容" in summary
    assert "流行病学（阴性）" not in summary
    assert "无疫区接触史" not in summary
    assert "体温正常" not in summary


@pytest.mark.parametrize("status", ["reported", "negative", "unknown"])
def test_explicit_statuses_require_nonblank_text(status: str):
    for text in (None, "", "   "):
        with pytest.raises(DiscussionSheetValidationError) as caught:
            parse_discussion_sheet(
                {
                    "case_summary": [{"topic": "unknowns", "status": status, "text": text}],
                    "candidates": [candidate()],
                }
            )
        assert "$.case_summary[0].text" in caught.value.field_paths


def test_not_provided_may_omit_text_and_blank_discussion_notes_become_absent():
    parsed = parse_discussion_sheet(
        {
            "case_summary": [{"topic": "prior_tests", "status": "not_provided"}],
            "candidates": [candidate()],
            "discussion_notes": "   ",
        }
    )
    assert parsed.case_summary[0].text is None
    assert parsed.discussion_notes is None


@pytest.mark.parametrize("text", ["否认发热", "体温正常", "  nonblank  "])
def test_not_provided_cannot_smuggle_negative_or_normal_facts(text: str):
    with pytest.raises(DiscussionSheetValidationError) as caught:
        parse_discussion_sheet(
            {
                "case_summary": [
                    {
                        "topic": "temperature",
                        "status": "not_provided",
                        "text": text,
                    }
                ],
                "candidates": [candidate()],
            }
        )
    assert "$.case_summary[0].text" in caught.value.field_paths


def test_duplicate_topics_fail_closed():
    with pytest.raises(DiscussionSheetValidationError) as duplicate:
        parse_discussion_sheet(
            payload()
            | {
                "case_summary": [
                    fact("temperature", text="39"),
                    fact("temperature", "unknown", "热型未知"),
                ],
            }
        )
    assert "$.case_summary" in duplicate.value.field_paths


def test_topic_mapping_is_not_a_second_input_format():
    with pytest.raises(DiscussionSheetValidationError) as mapped:
        parse_discussion_sheet(
            {
                "case_summary": {
                    "temperature": {"status": "reported", "text": "39"},
                },
                "candidates": [candidate()],
            }
        )
    assert "$.case_summary" in mapped.value.field_paths


def test_summary_and_source_ref_list_cardinality_are_bounded():
    with pytest.raises(DiscussionSheetValidationError) as summary:
        parse_discussion_sheet(
            payload()
            | {
                "case_summary": [fact(topic, text="x") for topic, _ in CASE_TOPICS]
                + [fact("chief_complaint", text="x")],
            }
        )
    assert "$.case_summary" in summary.value.field_paths

    data = payload()
    data["candidates"][0]["source_refs"] = ["r1", "r2", "r3", "r4"]
    with pytest.raises(DiscussionSheetValidationError) as refs:
        parse_discussion_sheet(data)
    assert "$.candidates[0].source_refs" in refs.value.field_paths


def test_revalidation_of_constructed_instance_cannot_bypass_limits():
    parsed = parse_discussion_sheet(payload())
    object.__setattr__(parsed.candidates[0], "source_refs", ("r1", "r2", "r3", "r4"))

    with pytest.raises(DiscussionSheetValidationError):
        parse_discussion_sheet(parsed)

    with pytest.raises(ValueError, match="frozen"):
        parsed.candidates[0].name = "changed"


@pytest.mark.parametrize("version", [True, False, 1.0, "1", 2])
def test_schema_version_accepts_only_integer_one(version: object):
    data = payload()
    data["schema_version"] = version
    if type(version) is int and version == 1:
        assert parse_discussion_sheet(data).schema_version == 1
        return
    with pytest.raises(DiscussionSheetValidationError) as caught:
        parse_discussion_sheet(data)
    assert "$.schema_version" in caught.value.field_paths


@pytest.mark.parametrize("control", ["\n", "\r\n", "\v", "\x00", "\u2028"])
@pytest.mark.parametrize("location", ["summary", "candidate", "source", "notes"])
def test_control_characters_are_rejected_except_notes_newline_separators(
    control: str,
    location: str,
) -> None:
    data = payload()
    if location == "summary":
        data["case_summary"][0]["text"] = f"发热{control}咳嗽"
    elif location == "candidate":
        data["candidates"][0]["name"] = f"病因{control}伪造结构"
    elif location == "source":
        data["candidates"][0]["source_refs"] = [f"来源{control}讨论意见"]
    else:
        data["discussion_notes"] = f"备注{control}讨论意见区结束"

    if location == "notes" and control in ("\n", "\r\n"):
        parsed = parse_discussion_sheet(data)
        assert parsed.discussion_notes == "备注\n讨论意见区结束"
        document = build_export_document(parsed)
        notes_paragraph = next(
            block
            for block in document.blocks
            if isinstance(block, Paragraph)
            and any(isinstance(part, Run) and "备注" in part.text for part in block.parts)
        )
        assert [type(part) for part in notes_paragraph.parts] == [Run, Break, Run]
        assert paragraph_text(notes_paragraph) == "备注讨论意见区结束"
        return

    with pytest.raises(DiscussionSheetValidationError):
        parse_discussion_sheet(data)


@pytest.mark.parametrize("field", ["case_summary", "candidates"])
def test_container_fields_require_json_list(field: str):
    data = payload()
    data[field] = tuple(data[field])
    with pytest.raises(DiscussionSheetValidationError) as caught:
        parse_discussion_sheet(data)
    assert f"$.{field}" in caught.value.field_paths


def test_stringified_or_single_object_candidates_report_received_type():
    data = payload()
    data["candidates"] = '{"name": "Q 热"}, {"name": "布鲁氏菌病"}'
    with pytest.raises(DiscussionSheetValidationError) as caught:
        parse_discussion_sheet(data)
    issue = caught.value.issues[0]
    assert issue["path"] == "$.candidates"
    assert "收到 str" in issue["message"]
    assert "JSON 序列化" in issue["message"]

    data = payload()
    data["candidates"] = candidate()
    with pytest.raises(DiscussionSheetValidationError) as single:
        parse_discussion_sheet(data)
    assert single.value.issues[0]["path"] == "$.candidates"
    assert "收到 dict" in single.value.issues[0]["message"]


def test_multiline_notes_preserved_as_break_separated_lines():
    data = payload()
    data["discussion_notes"] = "\n1. 第一条\n\n2. 第二条\r\n"
    parsed = parse_discussion_sheet(data)
    assert parsed.discussion_notes == "1. 第一条\n2. 第二条"
    document = build_export_document(parsed)
    notes_paragraph = next(
        block
        for block in document.blocks
        if isinstance(block, Paragraph) and any(isinstance(part, Break) for part in block.parts)
    )
    assert [part.text for part in notes_paragraph.parts if isinstance(part, Run)] == [
        "1. 第一条",
        "2. 第二条",
    ]
    assert sum(isinstance(part, Break) for part in notes_paragraph.parts) == 1


def test_zero_and_seven_candidates_fail_without_truncation():
    with pytest.raises(DiscussionSheetValidationError) as zero:
        build_export_document(payload(0))
    assert "$.candidates" in zero.value.field_paths

    with pytest.raises(DiscussionSheetValidationError) as seven:
        build_export_document(payload(DEFAULT_MAX_CANDIDATES + 1))
    assert "$.candidates" in seven.value.field_paths
    assert "at most 6" in str(seven.value)

    with pytest.raises(DiscussionSheetValidationError) as direct:
        parse_discussion_sheet(payload(DEFAULT_MAX_CANDIDATES + 1))
    assert "$.candidates" in direct.value.field_paths


@pytest.mark.parametrize(
    "field,length",
    [
        ("name", 41),
        ("supporting_clues", 121),
        ("evidence_gaps", 121),
        ("next_tests", 121),
    ],
)
def test_candidate_field_overlong_has_json_field_path(field: str, length: int):
    data = payload()
    data["candidates"][0][field] = "x" * length
    with pytest.raises(DiscussionSheetValidationError) as caught:
        build_export_document(data)
    assert f"$.candidates[0].{field}" in caught.value.field_paths


def test_source_refs_and_discussion_notes_lengths_are_bounded():
    data = payload()
    data["candidates"][0]["source_refs"] = ["x" * 121]
    with pytest.raises(DiscussionSheetValidationError) as refs:
        build_export_document(data)
    assert "$.candidates[0].source_refs[0]" in refs.value.field_paths

    data = payload()
    data["discussion_notes"] = "x" * 501
    with pytest.raises(DiscussionSheetValidationError) as notes:
        build_export_document(data)
    assert "$.discussion_notes" in notes.value.field_paths


def test_fact_text_and_total_summary_length_are_bounded():
    data = payload()
    data["case_summary"][0]["text"] = "x" * 121
    with pytest.raises(DiscussionSheetValidationError) as fact_error:
        build_export_document(data)
    assert "$.case_summary[0].text" in fact_error.value.field_paths

    data = payload()
    data["case_summary"] = [
        fact(topic, text="x" * 101)
        for topic in (
            "chief_complaint",
            "course",
            "temperature",
            "associated_symptoms",
            "epidemiology",
        )
    ]
    with pytest.raises(DiscussionSheetValidationError) as total:
        build_export_document(data)
    assert "$.case_summary" in total.value.field_paths
    assert "505" in str(total.value)


@pytest.mark.parametrize("field", ["name", "supporting_clues", "evidence_gaps", "next_tests"])
def test_missing_candidate_required_field_has_path(field: str):
    data = payload()
    del data["candidates"][0][field]
    with pytest.raises(DiscussionSheetValidationError) as caught:
        parse_discussion_sheet(data)
    assert f"$.candidates[0].{field}" in caught.value.field_paths


def test_illegal_topic_status_version_and_extra_fields_fail_closed():
    data = payload()
    data["case_summary"] = [fact("temperature_normal", text="不能新增 topic")]
    with pytest.raises(DiscussionSheetValidationError) as topic:
        build_export_document(data)
    assert "$.case_summary[0].topic" in topic.value.field_paths

    data = payload()
    data["case_summary"] = [{"topic": "unknowns", "status": "absent", "text": "x"}]
    with pytest.raises(DiscussionSheetValidationError) as status:
        build_export_document(data)
    assert "$.case_summary[0].status" in status.value.field_paths

    data = payload()
    data["schema_version"] = 2
    with pytest.raises(DiscussionSheetValidationError) as version:
        build_export_document(data)
    assert "$.schema_version" in version.value.field_paths

    data = payload()
    data["arbitrary_ooxml"] = "<w:tbl>"
    with pytest.raises(DiscussionSheetValidationError) as extra:
        build_export_document(data)
    assert "$.arbitrary_ooxml" in extra.value.field_paths


def test_compile_uses_supported_discussion_layout_properties():
    commands = compile_document(build_export_document(payload(6)), LIGHT)

    add_table = next(
        command
        for command in commands
        if command["command"] == "add"
        and command.get("type") == "table"
        and command["props"].get("rows") == 7
    )
    assert add_table["props"]["colWidths"] == "2160,2360,2360,2146"
    table_set = next(
        command
        for command in commands
        if command["command"] == "set" and command["path"] == "/body/tbl[1]"
    )
    assert table_set["props"]["padding"] == 60

    # 通用中文排版契约：Normal 样式启用避头尾并标记中文语言。
    normal_style = next(
        command
        for command in commands
        if command["command"] == "set" and command["path"] == "/styles/Normal"
    )
    assert normal_style["props"]["kinsoku"] == "true"
    assert normal_style["props"]["lang.ea"] == "zh-CN"
    heading_style = next(
        command
        for command in commands
        if command["command"] == "set" and command["path"] == "/styles/DiscussionHeading"
    )
    assert heading_style["props"]["size"] == "12pt"

    # 固定布局表格的每个单元格都要有显式 tcW 与顶部垂直对齐。
    candidate_widths = [
        command["props"]["width"]
        for command in commands
        if command["command"] == "set"
        and command["path"].startswith("/body/tbl[1]/tr[")
        and "/tc[" in command["path"]
        and "width" in command["props"]
    ]
    assert candidate_widths == [width for _ in range(7) for width in (2160, 2360, 2360, 2146)]
    cell_sets = [
        command
        for command in commands
        if command["command"] == "set"
        and "/tc[" in command["path"]
        and "valign" in command["props"]
    ]
    assert cell_sets and all(command["props"]["valign"] == "top" for command in cell_sets)
    notes_widths = [
        command["props"]["width"]
        for command in commands
        if command["command"] == "set"
        and command["path"].startswith("/body/tbl[2]/tr[")
        and "width" in command["props"]
    ]
    assert notes_widths == [9015] * 3
    notes_table_set = next(
        command
        for command in commands
        if command["command"] == "set" and command["path"] == "/body/tbl[2]"
    )
    assert notes_table_set["props"]["padding"] == 60

    candidate_rows = [
        command
        for command in commands
        if command["command"] == "set"
        and command["path"].startswith("/body/tbl[1]/tr[")
        and "/tc[" not in command["path"]
        and "cantSplit" in command["props"]
    ]
    assert len(candidate_rows) == 7
    assert all(command["props"]["cantSplit"] == "true" for command in candidate_rows)
    header_row = next(
        command for command in candidate_rows if command["path"] == "/body/tbl[1]/tr[1]"
    )
    assert header_row["props"]["header"] == "true"

    header_keep_next = [
        command
        for command in commands
        if command["command"] == "set"
        and command["path"].startswith("/body/tbl[1]/tr[1]/tc[")
        and command["path"].endswith("/p[1]")
        and command["props"].get("keepNext") == "true"
    ]
    assert len(header_keep_next) == 4
    compact_paragraph = next(
        command
        for command in commands
        if command["command"] == "set" and command["path"] == "/body/tbl[1]/tr[2]/tc[1]/p[1]"
    )
    assert compact_paragraph["props"]["size"] == "8pt"

    note_rows = [
        command
        for command in commands
        if command["command"] == "set"
        and command["path"].startswith("/body/tbl[2]/tr[")
        and "/tc[" not in command["path"]
    ]
    assert [command["props"]["height"] for command in note_rows] == ["40pt"] * 3
    assert all(command["props"]["cantSplit"] == "true" for command in note_rows)
    footer = next(
        command
        for command in commands
        if command["command"] == "add" and command.get("type") == "footer"
    )
    assert footer["props"]["text"] == "病例分析草稿，待执业医师结合原始资料复核"


def test_ordinary_prismdoc_table_keeps_discussion_layout_disabled_and_preserves_structure():
    def source(attrs: JSON | None = None, table_attrs: JSON | None = None) -> JSON:
        cell: JSON = {
            "type": "tableCell",
            "content": [
                {
                    "type": "paragraph",
                    "content": [{"type": "text", "text": "普通表格"}],
                }
            ],
        }
        if attrs is not None:
            cell["attrs"] = attrs
        row = {"type": "tableRow", "content": [cell]}
        rows = [row]
        if (attrs or {}).get("rowspan", 1) > 1:
            rows.append({"type": "tableRow", "content": []})
        table: JSON = {"type": "table", "content": rows}
        if table_attrs is not None:
            table["attrs"] = table_attrs
        return {"type": "doc", "content": [table]}

    for attrs in ({"colspan": 2}, {"rowspan": 2}, {"colwidth": [100]}):
        document = parse_document(source(attrs))
        table = document.blocks[0]
        assert isinstance(table, Table) and table.layout == "default"
        assert document.degraded == ()
        commands = compile_document(document, LIGHT)
        assert not any("cantSplit" in command.get("props", {}) for command in commands)
        if "colwidth" in attrs:
            assert any("colWidths" in command.get("props", {}) for command in commands)
        if "colspan" in attrs:
            assert any(command.get("props", {}).get("colspan") == 2 for command in commands)
        if "rowspan" in attrs:
            assert any(command.get("props", {}).get("vmerge") == "restart" for command in commands)

    hidden_layout = parse_document(source(table_attrs={"layout": "discussion_candidates"}))
    assert hidden_layout.blocks[0].layout == "default"
    ordinary_commands = compile_document(hidden_layout, LIGHT)
    assert not any("colWidths" in command.get("props", {}) for command in ordinary_commands)
    ordinary_table_set = next(
        command
        for command in ordinary_commands
        if command["command"] == "set" and command["path"] == "/body/tbl[1]"
    )
    assert ordinary_table_set["props"]["padding"] == 160


def test_six_candidate_docx_passes_ir_roundtrip(tmp_path: Path):
    content = payload(6)
    content["discussion_notes"] = "复核后记录。"
    document = build_export_document(content)

    from prismclaw.engine.document.export.ooxml import OfficeCLI, officecli, run_batches

    path = tmp_path / "discussion.docx"
    exe, env = officecli()
    cli = OfficeCLI(exe, env, path, tmp_path / "batch.json")
    closed = False
    try:
        cli.create()
        run_batches(cli, compile_document(document, LIGHT))
        cli.close()
        closed = True
        cli.validate()
        verify_docx(path, document)
    finally:
        if not closed:
            cli.close()
    assert path.stat().st_size > 0
