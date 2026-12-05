"""P3-02 / P4-05 产出路由纯函数验收：归属判定与格式声明解析。

这两个函数决定「同名整篇重写是否另起 docId」与「自动导出是否触发」，都曾
出现真实缺陷（重写另起 docId、侧车名拼成 ``.pdoc.pdoc.export``），故以可
证伪断言锁死，不为旧行为保留兼容分支。
"""

from __future__ import annotations

import pytest

from prismclaw.engine.document import (
    EXPORT_REQUEST_SUFFIX,
    materialize_prismdoc,
    read_export_request,
    split_prismdoc_keys,
)


# ── split_prismdoc_keys：只登记本轮首次出现的新标题 ──


def test_new_title_is_created():
    key = "sessions/s1/outbox/报告.pdoc"
    created, rewritten = split_prismdoc_keys([key], {})
    assert created == [key]
    assert rewritten == []


def test_same_title_rewrite_is_not_registered_again():
    """同名 .pdoc 已在本轮基线里 → 整篇重写，绝不能再 materialize 新 docId。"""
    key = "sessions/s1/outbox/报告.pdoc"
    created, rewritten = split_prismdoc_keys([key], {key: "sig-old"})
    assert created == []
    assert rewritten == [key]


def test_baseline_compares_by_basename():
    """基线键是完整路径；判定按文件名，跨轮同目录同名仍算重写。"""
    key = "sessions/s1/outbox/报告.pdoc"
    created, rewritten = split_prismdoc_keys(
        [key], {"sessions/s0/outbox/报告.pdoc": "sig-old"}
    )
    assert created == []
    assert rewritten == [key]


def test_mixed_files_only_new_titles_are_created():
    files = [
        "sessions/s1/outbox/报告.pdoc",  # 基线已有 → rewritten
        "sessions/s1/outbox/补充意见.pdoc",  # 换标题 → 合法新建
        "sessions/s1/outbox/notes.md",  # 非 .pdoc → 忽略
        "sessions/s1/outbox/报告.pdoc.export",  # 声明文件 → 忽略
    ]
    created, rewritten = split_prismdoc_keys(
        files, {"sessions/s1/outbox/报告.pdoc": "sig"}
    )
    assert created == ["sessions/s1/outbox/补充意见.pdoc"]
    assert rewritten == ["sessions/s1/outbox/报告.pdoc"]


def test_empty_input():
    assert split_prismdoc_keys([], {"x.pdoc": "sig"}) == ([], [])


# ── read_export_request：侧车文件名必须是 <标题>.pdoc.export ──


@pytest.fixture
def outbox(tmp_path):
    (tmp_path / "outbox").mkdir()
    return tmp_path


def test_export_request_reads_sidecar(outbox):
    """锁死侧车命名：拼成 ``报告.pdoc.pdoc.export`` 会读不到而返回 None。"""
    (outbox / "outbox" / "报告.pdoc").write_text("# 标题", encoding="utf-8")
    sidecar = outbox / "outbox" / ("报告" + EXPORT_REQUEST_SUFFIX)
    sidecar.write_text("docx\n", encoding="utf-8")
    assert sidecar.name == "报告.pdoc.export"
    assert (
        read_export_request(session_root=outbox, outbox_rel="报告.pdoc") == "docx"
    )


@pytest.mark.parametrize(
    "raw, expected",
    [
        ("pdf", "pdf"),
        (" PDF \n", "pdf"),
        ("DOCX", "docx"),
        ("txt", None),
        ("docx pdf", None),
        ("", None),
    ],
)
def test_export_request_values(outbox, raw, expected):
    (outbox / "outbox" / "报告.pdoc.export").write_text(raw, encoding="utf-8")
    assert (
        read_export_request(session_root=outbox, outbox_rel="报告.pdoc") == expected
    )


def test_export_request_missing_sidecar_fails_open(outbox):
    (outbox / "outbox" / "报告.pdoc").write_text("# 标题", encoding="utf-8")
    assert read_export_request(session_root=outbox, outbox_rel="报告.pdoc") is None


@pytest.mark.parametrize(
    "rel",
    [
        "../报告.pdoc",
        "a/b/../报告.pdoc",
        "/abs/报告.pdoc",
        "notes.md",
        "报告.pdoc.export",
    ],
)
def test_export_request_rejects_unsafe_or_wrong_suffix(outbox, rel):
    (outbox / "outbox" / "报告.pdoc.export").write_text("pdf", encoding="utf-8")
    assert read_export_request(session_root=outbox, outbox_rel=rel) is None


def test_materialize_persists_source_path(tmp_path):
    """V2 §8.1：materialize 必须把 outbox 相对路径写进 meta，工具门才有精确映射。"""
    session_root = tmp_path / "sessions" / "s1"
    outbox = session_root / "outbox"
    outbox.mkdir(parents=True)
    (outbox / "报告.pdoc").write_text("# 标题\n\n正文", encoding="utf-8")
    result = materialize_prismdoc(
        session_root=session_root,
        session_id="s1",
        user_id="u1",
        workspace_id="w1",
        message_id="m1",
        outbox_rel="报告.pdoc",
    )
    assert result is not None
    _store, meta, _envelope, _batch = result
    assert meta.sourcePath == "报告.pdoc"
