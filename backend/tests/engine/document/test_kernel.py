"""P1 内核可证伪验收：C2 / C4 / C5 / C6 / C16 + 九种 op + compaction。

这些是方案 §13 的出口断言，不是为兼容旧逻辑保留的测试。
"""

from __future__ import annotations

import copy

import pytest

from prismclaw.engine.document import (
    apply,
    commit,
    confirm,
    create_document,
    doc_to_markdown,
    ensure_node_ids,
    find_node,
    find_quote_snapshot,
    markdown_to_nodes,
    open_batch,
    replay,
    revert,
    structure_summary,
    validate_anchors,
)
from prismclaw.infra.workspace_paths import DOCUMENTS_DIR_NAME, session_dir_in
from prismclaw.schema.document import DocQuote
from prismclaw.schema.shared.exceptions import DocumentError
from prismclaw.schema.shared.utils import new_quote_id, utc_now

SAMPLE_MD = (
    "# 股权转让纠纷民事起诉状\n\n"
    "正文 **粗体** 与 `code`。\n\n"
    "| 项 | 值 |\n|---|---|\n| 甲 | 1 |\n| 乙 | 2 |\n\n"
    "- 第一条\n- 第二条\n"
)


@pytest.fixture
def docs_root(tmp_path):
    return tmp_path / "documents"


def _create(docs_root, *, content=None):
    doc, degraded = markdown_to_nodes(SAMPLE_MD) if content is None else (content, [])
    return create_document(
        docs_root,
        session_id="s1",
        owner_user_id="u1",
        workspace_id="w1",
        title="起诉状",
        message_id="m1",
        content=doc,
    ), degraded


def test_mapper_roundtrip_structure_and_degradation(docs_root):
    doc, degraded = markdown_to_nodes(SAMPLE_MD)
    assert degraded == []
    types = [n["type"] for n in doc["content"]]
    assert types == ["heading", "paragraph", "table", "bulletList"]
    assert all((n.get("attrs") or {}).get("nodeId") for n in doc["content"])
    md = doc_to_markdown(doc)
    assert "# 股权转让纠纷民事起诉状" in md
    assert "| 甲 | 1 |" in md
    assert "- 第一条" in md
    assert "n_001" in structure_summary(doc)

    degraded_doc, degraded = markdown_to_nodes("![图](a.png)\n\n<div>raw</div>")
    assert len(degraded) == 2
    assert degraded_doc["content"][0]["type"] == "paragraph"


def test_create_emits_full_envelope_c2(docs_root):
    (store, meta, result, envelope), _ = _create(docs_root)
    assert result.revision == 1
    assert meta.headRevision == 1
    assert len(store.read_events()) == 1
    assert set(envelope) == {
        "docId",
        "sessionId",
        "messageId",
        "revision",
        "baseRevision",
        "batchId",
        "contentHash",
        "ts",
    }
    assert envelope["docId"] == meta.id
    assert envelope["contentHash"] == meta.headContentHash
    assert store.read_events()[0]["parentHash"] == ""


def test_c4_unreferenced_nodes_byte_identical(docs_root):
    (store, _meta, _res, _env), _ = _create(docs_root)
    ids = [n["attrs"]["nodeId"] for n in store.read_content()["content"]]
    ai_target, user_edited = ids[1], ids[2]  # paragraph / table（含用户手改）

    commit(
        store,
        base_revision=1,
        patches=[{"op": "set_text", "nodeId": user_edited, "text": "用户手改"}],
        actor="user",
        message_id="m2",
    )
    before = copy.deepcopy(find_node(store.read_content(), user_edited)[2])
    commit(
        store,
        base_revision=2,
        patches=[{"op": "set_text", "nodeId": ai_target, "text": "AI 改写"}],
        actor="ai",
        message_id="m3",
    )
    assert find_node(store.read_content(), user_edited)[2] == before
    assert "用户手改" in str(find_node(store.read_content(), user_edited)[2])


def test_c5_confirm_zero_event_zero_version(docs_root):
    (store, _meta, _res, _env), _ = _create(docs_root)
    batch = open_batch(store, message_id="m1")
    batch.eventSeqs = [1]
    store.write_batch(batch)
    ev0 = len(store.read_events())
    rev0 = store.read_meta().headRevision
    hash0 = store.read_meta().headContentHash

    settled = confirm(store, batch.id)
    assert settled.status == "confirmed"
    assert len(store.read_events()) == ev0
    assert store.read_meta().headRevision == rev0
    assert store.read_meta().headContentHash == hash0


def test_c6_revert_monotonic_and_stale_put_rejected(docs_root):
    (store, _meta, _res, _env), _ = _create(docs_root)
    ids = [n["attrs"]["nodeId"] for n in store.read_content()["content"]]
    target, keep = ids[1], ids[2]
    commit(
        store,
        base_revision=1,
        patches=[{"op": "set_text", "nodeId": keep, "text": "用户手改"}],
        actor="user",
        message_id="m2",
    )
    r3, _ = commit(
        store,
        base_revision=2,
        patches=[{"op": "set_text", "nodeId": target, "text": "AI 改写"}],
        actor="ai",
        message_id="m3",
    )
    assert r3.revision == 3

    batch = open_batch(store, message_id="m3")
    batch.eventSeqs = [3]
    batch.baseRevision = 2
    store.write_batch(batch)
    outcome, result, _env = revert(store, batch_id=batch.id)
    assert outcome == "reverted"
    assert result.revision == 4
    assert store.read_meta().headRevision == 4
    assert "AI 改写" not in str(find_node(store.read_content(), target)[2])
    assert "用户手改" in str(find_node(store.read_content(), keep)[2])

    with pytest.raises(DocumentError) as exc:
        commit(store, base_revision=3, patches=[], actor="user", message_id="m5")
    assert exc.value.code == "REVISION_CONFLICT"
    assert exc.value.status == 409


def test_cas_conflict_exposes_missed_events(docs_root):
    (store, _m, _r, _e), _ = _create(docs_root)
    with pytest.raises(DocumentError) as exc:
        commit(store, base_revision=0, patches=[], actor="user", message_id="m2")
    assert exc.value.code == "REVISION_CONFLICT"
    assert exc.value.detail["headRevision"] == 1
    assert len(exc.value.detail["missedEvents"]) == 1


def test_patch_anchor_missing_and_sequential_insert(docs_root):
    (store, _m, _r, _e), _ = _create(docs_root)
    with pytest.raises(DocumentError) as exc:
        commit(
            store,
            base_revision=1,
            patches=[{"op": "delete", "nodeId": "n_999"}],
            actor="user",
            message_id="m2",
        )
    assert exc.value.code == "PATCH_ANCHOR_MISSING"
    assert exc.value.detail["missingNodeIds"] == ["n_999"]

    new_id = "n_new"
    patches = [
        {
            "op": "insert_after",
            "nodeId": "n_001",
            "nodes": [
                {
                    "type": "paragraph",
                    "attrs": {"nodeId": new_id},
                    "content": [{"type": "text", "text": "新块"}],
                },
            ],
        },
        {"op": "set_text", "nodeId": new_id, "text": "后续 patch 引用新块"},
    ]
    assert validate_anchors(store.read_content(), patches) == []
    result, _ = commit(store, base_revision=1, patches=patches, actor="user", message_id="m3")
    assert result.revision == 2
    assert "后续 patch 引用新块" in str(find_node(store.read_content(), new_id)[2])


def test_batch_already_open(docs_root):
    (store, _m, _r, _e), _ = _create(docs_root)
    first = open_batch(store, message_id="m1")
    with pytest.raises(DocumentError) as exc:
        open_batch(store, message_id="m2")
    assert exc.value.code == "BATCH_ALREADY_OPEN"
    assert exc.value.detail["openBatchId"] == first.id

    with pytest.raises(DocumentError) as exc2:
        commit(store, base_revision=1, patches=[], actor="ai", message_id="m3")
    assert exc2.value.code == "BATCH_ALREADY_OPEN"


def test_all_nine_node_patch_ops():
    doc = {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "attrs": {"nodeId": "a"},
                "content": [{"type": "text", "text": "hello"}],
            },
            {
                "type": "paragraph",
                "attrs": {"nodeId": "b"},
                "content": [{"type": "text", "text": "world"}],
            },
        ],
    }
    patches = [
        {
            "op": "replace",
            "nodeId": "a",
            "node": {
                "type": "heading",
                "attrs": {"level": 2},
                "content": [{"type": "text", "text": "H"}],
            },
        },
        {
            "op": "insert_after",
            "nodeId": "a",
            "nodes": [
                {
                    "type": "paragraph",
                    "attrs": {"nodeId": "c"},
                    "content": [{"type": "text", "text": "C"}],
                }
            ],
        },
        {
            "op": "insert_before",
            "nodeId": "b",
            "nodes": [
                {
                    "type": "paragraph",
                    "attrs": {"nodeId": "d"},
                    "content": [{"type": "text", "text": "D"}],
                }
            ],
        },
        {"op": "set_text", "nodeId": "c", "text": "CC"},
        {"op": "set_marks", "nodeId": "c", "from": 0, "to": 1, "marks": [{"type": "insertion"}]},
        {"op": "set_attrs", "nodeId": "d", "attrs": {"align": "center"}},
        {"op": "move", "nodeId": "d", "afterNodeId": None},
        {"op": "delete", "nodeId": "b"},
    ]
    out = apply(doc, patches)
    ids = [n["attrs"]["nodeId"] for n in out["content"]]
    assert ids == ["d", "a", "c"]
    assert out["content"][0]["attrs"]["nodeId"] == "d"  # set_attrs 不能改身份
    assert out["content"][0]["attrs"]["align"] == "center"
    assert find_node(out, "c")[2]["content"][0]["marks"] == [{"type": "insertion"}]
    assert find_node(out, "a")[2]["type"] == "heading"

    created = apply(
        {"type": "doc", "content": []},
        [
            {"op": "create_doc", "content": doc},
        ],
    )
    assert created == doc
    assert (
        ensure_node_ids(
            {
                "type": "doc",
                "content": [
                    {"type": "paragraph", "content": [{"type": "text", "text": "x"}]},
                ],
            }
        )["content"][0]["attrs"]["nodeId"]
        == "n_001"
    )


def test_compaction_keeps_revision_and_replay_equivalent(docs_root):
    (store, _m, _r, _e), _ = _create(docs_root)
    ids = [n["attrs"]["nodeId"] for n in store.read_content()["content"]]
    target = ids[1]
    for i in range(60):
        commit(
            store,
            base_revision=store.read_meta().headRevision,
            patches=[{"op": "set_attrs", "nodeId": target, "attrs": {"tick": i}}],
            actor="system",
            message_id=f"sys{i}",
        )
    # 每次 commit 都会按阈值自动 compaction，循环结束时前缀已被折叠；
    # 这里验证折叠结果本身，再验证幂等（阈值内不重复折叠）。
    events = store.read_events()
    head = store.read_meta().headRevision
    assert len(events) < 61
    assert head == 61
    assert any(e["kind"] == "snapshot" for e in events)
    assert replay(events) == store.read_content()
    assert not store.compact()


def test_quote_snapshot_survives_compaction_c16(docs_root):
    (store, meta, _r, _e), _ = _create(docs_root)
    ids = [n["attrs"]["nodeId"] for n in store.read_content()["content"]]
    quote = DocQuote(
        quoteId=new_quote_id(),
        docId=meta.id,
        sessionId=meta.sessionId,
        nodeIds=[ids[2]],
        baseRevision=1,
        contentHash="sha256:test",
        createdAt=utc_now(),
    )
    frozen = copy.deepcopy(store.read_content())
    store.write_quote(quote, frozen)
    events_before = len(store.read_events())
    rev_before = store.read_meta().headRevision

    for i in range(60):
        commit(
            store,
            base_revision=store.read_meta().headRevision,
            patches=[{"op": "set_attrs", "nodeId": ids[1], "attrs": {"tick": i}}],
            actor="system",
            message_id=f"sys{i}",
        )
    store.compact()

    loaded_quote, snapshot = store.read_quote(quote.quoteId)
    assert loaded_quote.baseRevision == 1
    assert snapshot == frozen  # 不受 compaction 折叠影响
    assert len(store.read_events()) != events_before
    assert store.read_meta().headRevision > rev_before


def test_find_quote_snapshot_is_readonly_and_session_scoped(tmp_path):
    """doc chip 悬浮预览：按 quoteId 取快照，不被 HEAD 改写、不跨用户可读。"""
    workspace_root = tmp_path / "ws"
    docs_root = session_dir_in(workspace_root, "s1") / DOCUMENTS_DIR_NAME
    (store, meta, _r, _e), _ = _create(docs_root)
    ids = [n["attrs"]["nodeId"] for n in store.read_content()["content"]]
    target = ids[1]
    frozen_text = "标记时的原文"
    frozen = {
        "type": "doc",
        "content": [
            {
                "type": "paragraph",
                "attrs": {"nodeId": target},
                "content": [{"type": "text", "text": frozen_text}],
            }
        ],
    }
    quote = DocQuote(
        quoteId=new_quote_id(),
        docId=meta.id,
        sessionId=meta.sessionId,
        nodeIds=[target],
        baseRevision=1,
        contentHash="sha256:test",
        createdAt=utc_now(),
    )
    store.write_quote(quote, frozen)

    commit(
        store,
        base_revision=1,
        patches=[{"op": "set_text", "nodeId": target, "text": "HEAD 已改写"}],
        actor="user",
        message_id="m2",
    )

    found = find_quote_snapshot(
        workspace_root=workspace_root,
        session_id="s1",
        quote_id=quote.quoteId,
        user_id="u1",
    )
    assert found is not None
    head, loaded, snapshot = found
    assert head.headRevision == 2
    assert loaded.baseRevision == 1
    preview = doc_to_markdown(snapshot)
    assert frozen_text in preview
    assert "HEAD 已改写" not in preview

    assert (
        find_quote_snapshot(
            workspace_root=workspace_root,
            session_id="s1",
            quote_id=quote.quoteId,
            user_id="other",
        )
        is None
    )
    assert (
        find_quote_snapshot(
            workspace_root=workspace_root,
            session_id="s2",
            quote_id=quote.quoteId,
            user_id="u1",
        )
        is None
    )
