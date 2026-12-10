"""Message display helpers extracted from routes.py.

Sanitization, content extraction, and display-message construction
utilities used by the session message endpoints.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from prismclaw.schema.agent.session import MessageEntry
from prismclaw.schema.agent.task_runtime import ReviewDecisionRecord
from prismclaw.schema.session import SessionTree
from prismclaw.schema.session.types import REVIEW_DECISION_CUSTOM_TYPE, CustomEntry
from prismclaw.schema.shared.path_sanitizer import redact_server_paths
from prismclaw.schema.shared.reference_block import strip_reference_block
from prismclaw.schema.shared.tool_markup import strip_tool_markup

# OOXML 段落锚点前缀：document_reader 在每段前加 ``[w14:paraId] `` 供 docx
# 编辑工具按段落定位。这是内部编辑句柄，对用户无意义——display 渲染（含刷新重放）
# 时剥离，避免气泡里冒出 ``[4B0CD5D4]`` 这类十六进制 ID 污染正文。
_PARA_ID_PREFIX_RE = re.compile(r"^\[[0-9A-Fa-f]{8}\]\s*")


def _iso_to_ms(ts: str | None) -> int | None:
    """Parse an ISO-8601 timestamp into epoch milliseconds (UTC).

    Returns None on any parse failure so the caller can silently skip
    duration computation rather than crash the entire message list.
    """
    if not isinstance(ts, str) or not ts:
        return None
    try:
        dt = datetime.fromisoformat(ts)
        return int(dt.timestamp() * 1000)
    except (ValueError, TypeError):
        return None


def build_raw_file_url(workspace_id: str, source_path: str) -> str:
    """构造后端附件的 HTTP 访问地址（存储无关的单一真相源）。

    返回 ``/api/files/raw?workspace_id=<wid>&path=<encoded source_path>``
    （不含 _token：浏览器 <img>/下载需鉴权时由前端按需补 _token 查询串，
    与 get_file_raw 的 _token fallback 一致）。

    云端部署下，source_path 只是逻辑相对路径；真正的文件落地/对象存储
    映射全部收口在后端 get_file_raw，前端只消费这个 HTTP 地址即可，
    无需感知 workspace_id 拼装规则或底层存储形态。
    """
    return (
        "/api/files/raw"
        f"?workspace_id={quote(workspace_id, safe='')}"
        f"&path={quote(source_path, safe='')}"
    )


def _message_has_visible_content(content: object) -> bool:
    if isinstance(content, str):
        return bool(content.strip())
    if not isinstance(content, list):
        return False
    for block in content:
        b_type = getattr(block, "type", None)
        if b_type == "text":
            text = getattr(block, "text", None)
            if isinstance(text, str) and text.strip():
                return True
        elif b_type == "image":
            return True
        elif b_type == "file":
            path = getattr(block, "path", None)
            if isinstance(path, str) and path.strip():
                return True
        elif isinstance(block, dict):
            t = block.get("type")
            if (
                t == "text"
                and isinstance(block.get("text"), str)
                and str(block.get("text")).strip()
            ):
                return True
            if t == "image":
                return True
            if (
                t == "file"
                and isinstance(block.get("path"), str)
                and str(block.get("path")).strip()
            ):
                return True
    return False


_THINKING_BLOCK = re.compile(r"<thinking>.*?</thinking>", re.IGNORECASE | re.DOTALL)
_SYSTEM_REMINDER_BLOCK = re.compile(
    r"<system-reminder>.*?</system-reminder>", re.IGNORECASE | re.DOTALL
)


def _sanitize_text(text: str, *, strip_references: bool = False) -> str:
    out = text or ""
    out = _SYSTEM_REMINDER_BLOCK.sub("", out)
    out = _THINKING_BLOCK.sub("", out)
    # 端点缺 tool-call parser 时模型会把原生调用标记写进正文；历史落库的旧
    # 消息也可能带着它们，回放出口统一剔除（与实时链路 strip_noise 同源）。
    out = strip_tool_markup(out)
    # 仅 assistant 的来源块是内部协议；用户可能原样讨论这段语法，不能删其正文。
    if strip_references:
        out = strip_reference_block(out)
    out = redact_server_paths(out)
    return out.strip()


def _try_recover_repr_blocks(raw: str) -> list[dict[str, Any]] | None:
    """Best-effort recovery for ContentBlock repr strings.

    When event_logger.message_entry() used ``str(list[ContentBlock])`` it wrote
    pydantic-model reprs like ``[ImageBlock(type='image', data='', ...),
    TextBlock(type='text', text='...')]`` into USER_MESSAGE event.content.
    After persistence and reload those reprs become plain Python strings
    — this helper detects that signature and reconstructs typed block dicts.

    The format is our own pydantic model repr, stable across versions.
    """
    if not isinstance(raw, str) or not raw.startswith("["):
        return None
    if not any(tag in raw for tag in ("ImageBlock(", "TextBlock(", "FileBlock(")):
        return None

    # Split on pydantic model tags like ", ImageBlock(" and ", TextBlock("
    # — simple bracket-balanced scan avoids complex regex on repr internals.
    blocks: list[dict[str, Any]] = []
    # Detect all block-type occurrences first
    pattern = re.compile(r"(ImageBlock|TextBlock|FileBlock)\(([^)]*)\)")
    for match in pattern.finditer(raw):
        cls_name = match.group(1)
        body = match.group(2)
        block: dict[str, Any] = {"type": cls_name.replace("Block", "").lower()}
        # Parse key='value' pairs — values are repr of Python literals
        # (single-quoted strings, numbers, None). We only need fields we use.
        kv_pattern = re.compile(r"(\w+)=('[^']*'|\"[^\"]*\"|None|\d+(?:\.\d+)?)")
        for kv in kv_pattern.finditer(body):
            key = kv.group(1)
            val = kv.group(2)
            if val == "None":
                parsed: Any = None
            elif val.startswith("'") or val.startswith('"'):
                parsed = val[1:-1]
            else:
                try:
                    parsed = float(val) if "." in val else int(val)
                except ValueError:
                    parsed = val
            block[key] = parsed
        # 'type' is redundant since we derive it from class name
        block.pop("type", None)
        if "type" not in block:
            block["type"] = cls_name.replace("Block", "").lower()
        blocks.append(block)

    if not blocks:
        return None
    return blocks


def _sanitize_content(
    content: object,
    *,
    workspace_id: str | None = None,
    strip_references: bool = False,
) -> object:
    if isinstance(content, str):
        # Backward-compat: old sessions may have Python repr strings from
        # the buggy str(list[ContentBlock]) in event_logger.message_entry().
        recovered = _try_recover_repr_blocks(content)
        if recovered is not None:
            # Recurse into the list branch below for normal sanitization
            return _sanitize_content(
                recovered,
                workspace_id=workspace_id,
                strip_references=strip_references,
            )
        return _sanitize_text(content, strip_references=strip_references)
    if not isinstance(content, list):
        return content
    cleaned: list[dict[str, Any]] = []
    for block in content:
        if isinstance(block, dict):
            if block.get("type") == "text" and isinstance(block.get("text"), str):
                # 去 OOXML 段落锚点前缀 [w14:paraId]，该内部编辑句柄对用户无意义
                text = _PARA_ID_PREFIX_RE.sub("", block["text"], count=1)
                text = _sanitize_text(text, strip_references=strip_references)
                if text:
                    cleaned.append({**block, "text": text})
                continue
            # 非文本块原样透传；为 image/file 块补 backend 生成的 file_url
            # （刷新重放时让前端直接拿到 HTTP 地址，存储无关、无需前端拼装）。
            btype = block.get("type")
            if workspace_id and btype in ("image", "image_url", "file"):
                src = block.get("source_path") or block.get("path")
                if isinstance(src, str) and src.strip():
                    block = {**block, "file_url": build_raw_file_url(workspace_id, src.strip())}
            cleaned.append(block)
            continue
        b_type = getattr(block, "type", None)
        if b_type == "text":
            block_text = getattr(block, "text", None)
            if isinstance(block_text, str):
                # 去 OOXML 段落锚点前缀 [w14:paraId]（同 dict 分支）
                sanitized = _PARA_ID_PREFIX_RE.sub("", block_text, count=1)
                sanitized = _sanitize_text(sanitized, strip_references=strip_references)
                if sanitized:
                    cleaned.append({"type": "text", "text": sanitized})
            continue
        if b_type == "image":
            img_payload: dict[str, Any] = {"type": "image"}
            sp = getattr(block, "source_path", None)
            if isinstance(sp, str) and sp.strip():
                sp = sp.strip()
                img_payload["source_path"] = sp
                if workspace_id:
                    img_payload["file_url"] = build_raw_file_url(workspace_id, sp)
            mt = getattr(block, "mime_type", None)
            if isinstance(mt, str) and mt.strip():
                img_payload["mime_type"] = mt.strip()
            cleaned.append(img_payload)
            continue
        if b_type == "file":
            path = getattr(block, "path", None)
            name = getattr(block, "name", None)
            mime_type = getattr(block, "mime_type", None)
            is_source = getattr(block, "is_source_document", False)
            if isinstance(path, str):
                path = path.strip()
                payload: dict[str, Any] = {"type": "file", "path": path}
                if isinstance(name, str):
                    payload["name"] = name
                if isinstance(mime_type, str):
                    payload["mime_type"] = mime_type
                if is_source:
                    payload["is_source_document"] = True
                if workspace_id:
                    payload["file_url"] = build_raw_file_url(workspace_id, path)
                cleaned.append(payload)
            continue
    return cleaned


def _content_to_text(content: object) -> str:
    """把 content block 投影为纯文本——两个调用方：

    1. assistant 正文拼接 → 后续走 _sanitize_text，那里统一过滤服务器路径
    2. tool_result_by_call_id（历史回放的 ExecutionTimeline 工具结果展示）
       → 不过滤，工具执行细节对用户理解"AI 在做什么"是有意义的

    本函数只做结构投影，不做内容审查。
    """
    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return ""
    parts: list[str] = []
    for block in content:
        if isinstance(block, dict):
            if block.get("type") == "text" and isinstance(block.get("text"), str):
                parts.append(block["text"])
            elif block.get("type") == "file" and isinstance(block.get("path"), str):
                name = block.get("name")
                path = block["path"].strip()
                if path:
                    display_name = (
                        name.strip() if isinstance(name, str) and name.strip() else Path(path).name
                    )
                    parts.append(f"[附件] {display_name} ({path})")
            continue
        b_type = getattr(block, "type", None)
        if b_type == "text":
            text = getattr(block, "text", None)
            if isinstance(text, str):
                parts.append(text)
        elif b_type == "file":
            path = getattr(block, "path", None)
            if isinstance(path, str) and path.strip():
                name = getattr(block, "name", None)
                display_name = (
                    name.strip() if isinstance(name, str) and name.strip() else Path(path).name
                )
                parts.append(f"[附件] {display_name} ({path.strip()})")
    return "\n".join([p for p in parts if p is not None])


def _coerce_tool_arguments(args: object) -> dict[str, Any]:
    if isinstance(args, dict):
        return args
    if isinstance(args, str):
        raw = args.strip()
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}
    return {}


def _latest_reviews_by_source(
    tree: SessionTree,
) -> tuple[
    dict[tuple[str, str], tuple[ReviewDecisionRecord, int]],
    dict[tuple[str, str], str],
    dict[tuple[str, str], int],
    dict[tuple[str, str], int],
]:
    """扫描当前分支的裁决记录，按 ``(task_id, source_user_entry_id)`` 聚合。

    返回四元组：每 key 最新裁决与其 seq、最近一次交付失败的 decision id、
    该失败的 seq、以及每 key 最近一次 ``TERMINATE`` 裁决的 seq。
    """
    latest: dict[tuple[str, str], tuple[ReviewDecisionRecord, int]] = {}
    last_failure: dict[tuple[str, str], str] = {}
    last_failure_seq: dict[tuple[str, str], int] = {}
    terminal_review_seq: dict[tuple[str, str], int] = {}
    branch_ids = {entry.id for entry in tree.get_branch()}
    for entry in tree.entries.values():
        # 早期/测试桩 custom entry 可能没有接 parent 链；None 视为根级记录。
        # 有明确 parent_id 且不在当前 leaf 分支上的记录仍然排除。
        if entry.id not in branch_ids and entry.parent_id is not None:
            continue
        if not isinstance(entry, CustomEntry) or entry.custom_type != REVIEW_DECISION_CUSTOM_TYPE:
            continue
        try:
            record = ReviewDecisionRecord.model_validate(entry.data)
        except ValueError:
            continue
        source_id = record.source_user_entry_id
        if not source_id or not record.task_id:
            continue
        key = (record.task_id, source_id)
        previous = latest.get(key)
        if previous is None or entry.seq >= previous[1]:
            latest[key] = (record, entry.seq)
        if record.decision_verdict == "TERMINATE":
            terminal_review_seq[key] = max(entry.seq, terminal_review_seq.get(key, 0))
        if _is_delivery_failure(record) and entry.seq >= last_failure_seq.get(key, -1):
            last_failure[key] = record.decision_id
            last_failure_seq[key] = entry.seq

    return latest, last_failure, last_failure_seq, terminal_review_seq


def _is_delivery_failure(record: ReviewDecisionRecord) -> bool:
    return (
        record.decision_verdict == "TERMINATE"
        and record.terminal_reason == "blocked_no_progress"
        and record.verdict == "blocked"
        and any(item.status != "met" for item in record.acceptance_evaluation)
    )


def _prune_early_delivery_errors(messages: list[dict[str, Any]]) -> None:
    """同一 task/source 下只保留最后一个 assistant 组的终态失败。"""
    by_review: dict[tuple[str, str], list[int]] = {}
    for idx, m in enumerate(messages):
        if m.get("role") != "assistant" or not m.get("delivery_error"):
            continue
        review_key = m.get("_review_key")
        if isinstance(review_key, tuple) and len(review_key) == 2:
            by_review.setdefault(review_key, []).append(idx)

    for indices in by_review.values():
        for idx in indices[:-1]:
            messages[idx].pop("delivery_error", None)

    for m in messages:
        m.pop("_review_key", None)


def _build_display_messages(
    tree: SessionTree,
    *,
    review_utils: dict[str, Callable[..., object]] | None = None,
    retain_ids: set[str] | None = None,
    include_tombstones: bool = False,
) -> list[dict[str, Any]]:
    """把会话树投影为展示消息。

    ``retain_ids``：正文为空、无 tool_calls 也必须保留的 assistant entry
    （挂着 execution_timeline 等元数据）。不传则维持"不可见即丢弃"。

    ``include_tombstones``：仅 ``/sync`` 使用的清除信号。装配消息已不再携带
    失败时，用同 id 的空墓碑让客户端删掉此前显示的 system 兜底项；``/messages``
    不传，因为它按整页替换，不需要增量清除。
    """
    # 附件 URL 需要 workspace_id 才能拼出后端 /api/files/raw 地址；从 tree.header
    # 直接取（缺省 None 时不附加 file_url，向后兼容无 header 的测试桩）。
    workspace_id = getattr(getattr(tree, "header", None), "workspace_id", None)
    ordered = [tree.entries[eid] for eid in tree.order if eid in tree.entries]

    tool_result_by_call_id: dict[str, str] = {}
    for entry in ordered:
        if not isinstance(entry, MessageEntry):
            continue
        if entry.role != "tool":
            continue
        if not entry.tool_call_id:
            continue
        tool_result_by_call_id[entry.tool_call_id] = _content_to_text(entry.content)

    task_by_source: dict[str, str] = {}
    task_spec_seq_by_source: dict[str, int] = {}
    branch_ids = {entry.id for entry in tree.get_branch()}
    for entry in tree.entries.values():
        if entry.id not in branch_ids and entry.parent_id is not None:
            continue
        if not (
            isinstance(entry, CustomEntry)
            and entry.custom_type == "task_spec_snapshot"
        ):
            continue
        data = entry.data or {}
        tid = data.get("task_id")
        sid = data.get("source_user_entry_id")
        if not (isinstance(tid, str) and tid and isinstance(sid, str) and sid):
            continue
        if entry.seq >= task_spec_seq_by_source.get(sid, -1):
            task_spec_seq_by_source[sid] = entry.seq
            task_by_source[sid] = tid

    all_reviews, last_failure_by_key, failure_seq_by_key, terminal_seq_by_key = (
        _latest_reviews_by_source(tree)
    )
    source_tasks: dict[str, list[str]] = {}
    for tid, sid in all_reviews:
        source_tasks.setdefault(sid, []).append(tid)

    # 每个 source 只投影其最新 task 的裁决；旧 task 的失败不得在同轮再生成
    # 一条游离 system 错误。无 task_spec 的异常树仅在 task 唯一时允许无歧义回退。
    selected_keys: set[tuple[str, str]] = set()
    for sid, tids in source_tasks.items():
        current_tid = task_by_source.get(sid)
        if current_tid is not None:
            selected_keys.add((current_tid, sid))
        elif len(tids) == 1:
            selected_keys.add((tids[0], sid))
    latest_reviews = {
        key: value for key, value in all_reviews.items() if key in selected_keys
    }

    def review_for(
        source_id: str | None,
        task_id: str | None,
    ) -> tuple[ReviewDecisionRecord, int] | None:
        if not source_id or source_id not in user_turn_positions:
            # missing 标记、已分叉/不属于当前消息分支的 source 只保留审计意义，
            # 不做消息级猜测挂载。
            return None
        if task_id:
            return latest_reviews.get((task_id, source_id))
        task_ids = source_tasks.get(source_id, [])
        if len(task_ids) == 1:
            return latest_reviews.get((task_ids[0], source_id))
        return None

    user_turn_positions: dict[str, int] = {}
    for index, entry_id in enumerate(tree.order):
        turn_entry = tree.entries.get(entry_id)
        if isinstance(turn_entry, MessageEntry) and turn_entry.role == "user":
            user_turn_positions[turn_entry.id] = index
    out: list[dict[str, Any]] = []
    pending_tool_calls: list[dict[str, Any]] = []
    # 正文 = 完整转录（含中间迭代的自然语言过程说明）；
    # 思考/reasoning 与工具调用由前端分别渲染。
    # 列表每项是已拼接完成的一轮自然语言文本 str，所有迭代均计入正文。
    pending_assistant_text_parts: list[str] = []
    pending_assistant_last_raw_final: Any = None
    pending_assistant_id: str | None = None
    pending_assistant_ts: Any = None
    # 异常终止时补写的消息（metadata.interrupted）聚合后仍要给用户可见标记。
    pending_assistant_interrupted: bool = False
    # 展示消息聚合了多条 entry，增量对账需要"这组里最新的那次触碰"，
    # 因此与 tool_calls 同生命周期地追踪组内最大 seq，flush 时一并落盘。
    pending_assistant_seq: int = 0
    # 追踪上一条 user 消息的 epoch ms 与 entry id，供 duration 和交付失败归属。
    last_user_ts_ms: int | None = None
    last_user_entry_id: str | None = None
    active_task_id: str | None = None
    active_task_source_id: str | None = None
    pending_assistant_source_id: str | None = None
    pending_assistant_task_id: str | None = None
    pending_review_key: tuple[str, str] | None = None
    # user entry seq → 该 user 之前最近一次终态审查 seq。用于区分“同一 task
    # 的 steering 追问”和“上一任务已终结后的新 user run”。
    terminal_review_seq_by_source: dict[str, int] = {}
    latest_review_seq_by_source: dict[str, int] = {}
    for (task_id, source_id), seq in terminal_seq_by_key.items():
        if task_id == task_by_source.get(source_id):
            terminal_review_seq_by_source[source_id] = max(
                seq, terminal_review_seq_by_source.get(source_id, 0)
            )
    for (_task_id, source_id), (_record, seq) in latest_reviews.items():
        latest_review_seq_by_source[source_id] = max(
            seq, latest_review_seq_by_source.get(source_id, 0)
        )

    def flush_assistant() -> None:
        nonlocal \
            pending_tool_calls, \
            pending_assistant_text_parts, \
            pending_assistant_last_raw_final, \
            pending_assistant_id, \
            pending_assistant_ts, \
            pending_assistant_interrupted, \
            pending_assistant_seq, \
            pending_assistant_source_id, \
            pending_assistant_task_id, \
            pending_review_key
        delivery_review = review_for(pending_assistant_source_id, pending_assistant_task_id)
        if (
            not pending_assistant_text_parts
            and not pending_tool_calls
            # 正文为空但挂着元数据或失败 review 的回合必须出条，作为状态挂靠点。
            and not (retain_ids is not None and pending_assistant_id in retain_ids)
            and not (delivery_review is not None and _is_delivery_failure(delivery_review[0]))
        ):
            pending_tool_calls = []
            pending_assistant_text_parts = []
            pending_assistant_last_raw_final = None
            pending_assistant_id = None
            pending_assistant_ts = None
            pending_assistant_interrupted = False
            pending_assistant_seq = 0
            pending_assistant_source_id = None
            pending_assistant_task_id = None
            pending_review_key = None
            return
        # 正文 = 最后一条非空的自然语言答复（单一真相源）。
        # 中间迭代的过语已由 timeline projector._segment_texts 收集并在灰框展示，
        # 不应同时拼进正文蓝框。终态轮次（运行结束时仍在进行的那一轮，
        # 由 complete_no_tool_turn 落 session tree assistant entry）是正文的唯一来源；
        # 前面的轮次 content 已在执行层置空，这里取最后一条非空 part 即为终态轮。
        all_texts = list(pending_assistant_text_parts)
        content = ""
        for part in reversed(all_texts):
            if part.strip():
                content = part
                break
        latest_review = delivery_review
        review = latest_review[0] if latest_review is not None else None
        # review seq 先暂存，等全树投影完成后只提升该 key 的最后一个展示组，
        # 避免 100+ 中间组共享同一 seq 导致 /sync 同 seq 分页丢项。
        payload_review_seq = latest_review[1] if latest_review is not None else None
        # 审计归属用 task/source；显示位置跟随 assistant 实际所在的最近 user 轮，
        # 因此 steering 后的回答仍排在 steering 位置，不会被挪回原始提问。
        display_turn_id = last_user_entry_id or pending_assistant_source_id or ""
        turn_order = user_turn_positions.get(display_turn_id, 0)
        payload: dict[str, Any] = {
            "id": pending_assistant_id,
            "role": "assistant",
            "content": content,
            "timestamp": pending_assistant_ts,
            "seq": pending_assistant_seq,
            "turn_order": turn_order,
            "_review_seq": payload_review_seq,
            "_base_seq": pending_assistant_seq,
        }
        if review is not None and pending_review_key is not None:
            payload["_review_key"] = pending_review_key
        if review is not None and _is_delivery_failure(review):
            payload["source_user_entry_id"] = pending_assistant_source_id
            payload["delivery_error"] = {
                "decision_id": review.decision_id,
                "message": review.reason,
            }
        # 回填执行时长：assistant 消息时间戳 − 触发它的 user 消息时间戳。
        # 与 useChatSocket.chat.done 口径一致；实时场景 metadata 由前端写入，
        # 刷新重放场景由后端在此兜底，保证 durationMs 不丢失。
        _asst_ms = _iso_to_ms(pending_assistant_ts)
        metadata: dict[str, Any] = {}
        if _asst_ms is not None and last_user_ts_ms is not None:
            metadata["durationMs"] = max(0, _asst_ms - last_user_ts_ms)
        # 异常终止补写的消息：刷新后仍需给用户可见的中断标记
        if pending_assistant_interrupted:
            metadata["interrupted"] = True
        if metadata:
            payload["metadata"] = metadata
        if pending_tool_calls:
            simplified: list[dict[str, Any]] = []
            for tc in pending_tool_calls:
                if not isinstance(tc, dict):
                    continue
                tc_id = tc.get("id")
                raw_fn = tc.get("function")
                fn: dict[str, Any] = raw_fn if isinstance(raw_fn, dict) else {}
                name = fn.get("name")
                args = fn.get("arguments")
                if isinstance(tc_id, str) and isinstance(name, str) and name:
                    coerced_args = _coerce_tool_arguments(args)
                    # 契约边界归一化：历史重放读取已持久化的 tool_calls.arguments，
                    # 其中 AskUserQuestion 的 questions 可能是 LLM 原始非规范输出
                    # （缺 description / 字符串选项 / value/name 别名）。在此一次性
                    # 归一成可信 JSON，与实时 clarify_request 共用同一真相源，
                    # 前端只做直读渲染。
                    if (
                        "ask_user" in name.lower()
                        and isinstance(coerced_args, dict)
                        and "questions" in coerced_args
                    ):
                        coerced_args = dict(coerced_args)
                        _ncq = (review_utils or {}).get("normalize_clarify_questions")
                        coerced_args["questions"] = (
                            _ncq(coerced_args.get("questions"))
                            if _ncq
                            else coerced_args.get("questions")
                        )
                    simplified.append(
                        {
                            "id": tc_id,
                            "name": name,
                            "arguments": coerced_args,
                            "result": tool_result_by_call_id.get(tc_id, ""),
                            "status": "done",
                        }
                    )
            payload["tool_calls"] = simplified
        out.append(payload)
        pending_tool_calls = []
        pending_assistant_text_parts = []
        pending_assistant_last_raw_final = None
        pending_assistant_id = None
        pending_assistant_ts = None
        pending_assistant_interrupted = False
        pending_assistant_seq = 0
        pending_assistant_source_id = None
        pending_assistant_task_id = None
        pending_review_key = None

    for entry in ordered:
        if not isinstance(entry, MessageEntry):
            continue
        if entry.role == "tool":
            pending_assistant_seq = max(pending_assistant_seq, entry.seq)
            # 工具结果（包括 AskUserQuestion 的用户答案）都属于当前执行过程，
            # 不是展示层轮次边界；只有真正的下一条用户提问才能收束当前回答。
            continue
        sanitized_content = _sanitize_content(
            entry.content,
            workspace_id=workspace_id,
            strip_references=entry.role == "assistant",
        )
        has_visible_content = _message_has_visible_content(sanitized_content)
        # assistant entry 携带 tool_calls 时本身即为可见内容（工具调用需进
        # timeline），即便无文本也不应被跳过；正文为空但挂了 timeline /
        # 交付物元数据的回合由 retain_ids 保住。
        has_tool_calls = entry.role == "assistant" and bool(entry.tool_calls)
        is_retained = (
            entry.role == "assistant" and retain_ids is not None and entry.id in retain_ids
        )
        if not has_visible_content and not has_tool_calls and not is_retained:
            continue

        if entry.role == "user":
            # 旧版本曾把 HITL 答案落成带标记的 user entry。回放时跳过它，
            # 且不 flush：它是当前执行步骤，不是新的用户提问或回答边界。
            _legacy_meta = getattr(entry, "metadata", None)
            if (
                isinstance(_legacy_meta, dict)
                and _legacy_meta.get("kind") == "clarification_answer"
            ):
                continue
            flush_assistant()
            # 新 user 若位于上一 task 终态审查之后，是新 run 边界，不能继承
            # 旧 active task；审查之前的 steering user 才继续沿用原 task。
            previous_terminal_seq = (
                terminal_review_seq_by_source.get(active_task_source_id or "")
                if active_task_source_id is not None
                else None
            )
            if (
                previous_terminal_seq is not None
                and entry.seq > previous_terminal_seq
                and latest_review_seq_by_source.get(active_task_source_id or "", 0) <= entry.seq
            ):
                active_task_id = None
                active_task_source_id = None
            last_user_ts_ms = _iso_to_ms(entry.timestamp)
            last_user_entry_id = entry.id
            out.append(
                {
                    "id": entry.id,
                    "role": entry.role,
                    "content": sanitized_content,
                    "timestamp": entry.timestamp,
                    "seq": entry.seq,
                    "turn_order": user_turn_positions.get(entry.id, 0),
                    # 客户端乐观气泡的标识：客户端据此把本地消息 re-key 为
                    # 服务端 entry（id + seq），避免同一提问出现两个气泡。
                    "client_message_id": entry.client_message_id,
                    "pending_expert_gate": entry.pending_expert_gate,
                }
            )
            continue

        if entry.role == "assistant":
            if last_user_entry_id in task_by_source:
                active_task_source_id = last_user_entry_id
                active_task_id = task_by_source[last_user_entry_id]
            pending_assistant_source_id = active_task_source_id or last_user_entry_id
            pending_assistant_task_id = active_task_id
            if pending_assistant_task_id is None and pending_assistant_source_id is not None:
                candidates = source_tasks.get(pending_assistant_source_id, [])
                if len(candidates) == 1:
                    pending_assistant_task_id = candidates[0]
                    active_task_id = candidates[0]
                    active_task_source_id = pending_assistant_source_id
            if pending_assistant_source_id is not None and pending_assistant_task_id is not None:
                pending_review_key = (pending_assistant_task_id, pending_assistant_source_id)
            # 记录元数据（末迭代覆盖中间迭代，id/ts 指向最后一个 assistant entry）
            pending_assistant_id = entry.id
            pending_assistant_ts = entry.timestamp
            # 异常终止补写标记（正文/工具为空时仍保住聚合输出）
            pending_assistant_interrupted = pending_assistant_interrupted or entry.interrupted
            pending_assistant_seq = max(pending_assistant_seq, entry.seq)
            # 正文 = 完整转录（含中间迭代的自然语言过程说明）；
            # 思考/reasoning 与工具调用由前端分别渲染。
            # 每一轮 assistant entry 的文字均计入正文，不再区分是否最终答案。
            if has_visible_content:
                pending_assistant_text_parts.append(_content_to_text(sanitized_content))
                pending_assistant_last_raw_final = sanitized_content
            if entry.tool_calls:
                pending_tool_calls.extend([tc for tc in entry.tool_calls if isinstance(tc, dict)])
            continue

    flush_assistant()

    # 每个 key 的最后展示组必须获得最新 review seq；若失败承载组随后迁移，
    # 旧组也要获得同一 seq，才能通过 /sync 删除它上面的旧 delivery_error。
    last_group_index_by_key: dict[tuple[str, str], int] = {}
    for idx, message in enumerate(out):
        key = message.get("_review_key")
        if isinstance(key, tuple) and len(key) == 2:
            last_group_index_by_key[key] = idx
    for key, idx in last_group_index_by_key.items():
        review_seq = out[idx].get("_review_seq")
        if not isinstance(review_seq, int):
            continue
        out[idx]["seq"] = max(int(out[idx].get("seq") or 0), review_seq)
        failure_seq = failure_seq_by_key.get(key)
        if failure_seq is not None:
            # 失败发生时的承载组：原始消息 seq 不超过失败事件 seq 的最后一组。
            # 不能提升所有当前同 key 组，否则又回到 100 项共享 seq 的问题。
            earlier = [
                i for i, message in enumerate(out[: idx + 1])
                if message.get("_review_key") == key
                and int(message.get("_base_seq") or 0) <= failure_seq
            ]
            if earlier and earlier[-1] != idx:
                old_idx = earlier[-1]
                out[old_idx]["seq"] = max(int(out[old_idx].get("seq") or 0), review_seq)

    # 同一 task/source 的中间 assistant 组不保留终态失败；只留最后承载组。
    _prune_early_delivery_errors(out)

    # source user 后没有任何可展示 assistant/tool 组时，提供非持久系统失败项。
    # 已有 assistant 组的失败由 delivery_error 附着，不重复生成。
    attached_review_ids = {
        message.get("delivery_error", {}).get("decision_id")
        for message in out
        if message.get("role") == "assistant" and message.get("delivery_error")
    }
    for (task_id, source_id), (review, review_seq) in latest_reviews.items():
        if source_id not in user_turn_positions:
            # 无法关联到当前消息分支的旧/跨分支记录不做游离提示。
            continue
        turn_order = user_turn_positions[source_id]
        if not _is_delivery_failure(review):
            failed_decision_id = last_failure_by_key.get((task_id, source_id))
            if not include_tombstones or not failed_decision_id:
                continue
            # 无 assistant 组时，REPAIR/COMPLETE 会让旧 system 兜底消失。
            # 同 id 的清除墓碑让 /sync 和移动端能删掉已显示的旧项；它不占
            # 历史 offset、不计 message_count，也不进入模型上下文。
            failed_decision_id = last_failure_by_key[(task_id, source_id)]
            out.append(
                {
                    "id": f"delivery_failure:{failed_decision_id}",
                    "role": "system",
                    "content": "",
                    "timestamp": None,
                    "seq": review_seq,
                    "turn_order": turn_order,
                    "source_user_entry_id": source_id,
                    "task_id": task_id,
                    "projection_only": True,
                    "projection_tombstone": True,
                }
            )
            continue
        if review.decision_id in attached_review_ids:
            continue
        out.append(
            {
                "id": f"delivery_failure:{review.decision_id}",
                "role": "system",
                "content": review.reason,
                "timestamp": None,
                "seq": review_seq,
                "turn_order": turn_order,
                "source_user_entry_id": source_id,
                "task_id": task_id,
                "projection_only": True,
            }
        )
    for message in out:
        message.pop("_review_seq", None)
        message.pop("_base_seq", None)
    return out
