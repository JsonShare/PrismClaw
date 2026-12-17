#!/usr/bin/env python3
"""Validate the explicit research claim/receipt/delivery ledger.

This is an opt-in, package-local checker.  Other expert packages may carry
independent copies; this package never loads another package's implementation.
It verifies mechanical bindings and evidence scope only.  It does not read or
understand the cited source text, decide relevance, verify legal effect, parse
report prose, or enforce a global completion contract.

Usage:
    python source_ledger.py ledger.json --receipts receipt-export.json \
        --receipt-map receipt-map.json --delivery research.md \
        --research --output validation.json

The model-authored ledger uses source_id, never receipt_id.  A separate runtime
evidence exporter must produce the source_id_to_receipt_id map.  This checker
cannot authenticate that export if the model can also rewrite both evidence
files.

Exit codes: 0 = valid, 1 = validation failed, 2 = input/output error.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import Any

CLAIM_TYPES = frozenset({"material", "user_assertion", "assumption", "inference"})
SUPPORT_STATUSES = frozenset({"unknown", "supported", "contradicted", "mixed"})
RELEVANCE_STATUSES = frozenset({"direct", "indirect", "unrelated", "unknown"})
DETERMINATE_STATUSES = frozenset({"supported", "contradicted", "mixed"})
FULL_TEXT_SCOPES = frozenset({"provision_excerpt", "full_text", "content_excerpt"})
WORDING_STATUSES = frozenset({"qualified", "categorical", "verified", "authority_confirmed"})

TOP_LEVEL_FIELDS = frozenset(
    {
        "run_id",
        "delivery_path",
        "delivery_sha256",
        "sources",
        "claims",
        "gaps",
        "failed_attempts",
        "report_text",
    }
)
SOURCE_FIELDS = frozenset({"id", "title", "locator"})
CLAIM_FIELDS = frozenset(
    {
        "id",
        "text",
        "delivery_locator",
        "claim_type",
        "support_status",
        "source_refs",
        "wording",
    }
)
REF_FIELDS = frozenset({"source_id", "locator", "relevance_status"})
WORDING_FIELDS = frozenset({"status"})
RECEIPT_FIELDS = frozenset({"receipt_id", "run_id", "access_scope", "response_sha256", "locators"})
RECEIPT_MAP_FIELDS = frozenset(
    {
        "run_id",
        "source_id_to_receipt_id",
        "match_method",
        "requires_human_review",
        "unmatched_source_ids",
        "ambiguous_source_ids",
    }
)

SCOPE = (
    "仅校验字段、source_id 解析、独立 receipt-map 给出的本 run 收据绑定、"
    "response_sha256 是否存在、access_scope、引用定位、复核填写的 relevance_status、"
    "delivery_locator 非空与实际交付文件哈希。脚本不验证 delivery_locator 指向正文、"
    "claim 原文确实出现在交付中、source.locator 出现在 receipt.locators，"
    "也不核对 delivery_path 与 --delivery 是否同一路径。模型台账不得自报 receipt_id；"
    "receipt-map 与 receipts 必须由运行证据导出器生成。脚本不能认证这两个导出文件"
    "是否被有写权限者整体伪造，也不读取或理解收据正文，不证明来源真实、条文相关、"
    "完整、现行有效或结论成立；relevance_status 是复核输入而非语义证明。"
    "report_text 如提供也不会被理解或扫描。本脚本是显式研究任务的可选独立检查，"
    "不注册通用 completion hook；即使 ok=false，也不会自动阻止根运行标记 "
    "complete_verified。只有显式研究验收、benchmark adapter 或研究 agent 按技能要求"
    "采用并披露该结果时，才形成相应研究交付约束。普通咨询不调用本脚本即不受影响。"
)


def _non_empty_string(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _add(
    issues: list[dict[str, Any]],
    code: str,
    path: str,
    message: str,
    *,
    claim_id: str | None = None,
) -> None:
    issue: dict[str, Any] = {"code": code, "path": path, "message": message}
    if claim_id is not None:
        issue["claim"] = claim_id
    issues.append(issue)


def _reject_extra_fields(
    value: dict[str, Any],
    allowed: frozenset[str],
    path: str,
    issues: list[dict[str, Any]],
) -> None:
    for key in sorted(set(value) - allowed):
        _add(
            issues,
            "unexpected_field",
            f"{path}.{key}",
            "字段不在当前封闭契约中。",
        )


def _required_text(
    value: dict[str, Any],
    key: str,
    path: str,
    issues: list[dict[str, Any]],
) -> str | None:
    if not _non_empty_string(value.get(key)):
        _add(issues, "invalid_field", f"{path}.{key}", "必须是非空字符串。")
        return None
    return value[key].strip()


def _validate_receipt_export(
    raw: object,
    run_id: str | None,
    errors: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Index receipts without treating failed attempts as successful receipts."""
    if not isinstance(raw, dict):
        _add(errors, "invalid_receipt_export", "$.receipts_export", "收据导出必须是对象。")
        return {}
    if raw.get("run_id") != run_id or not _non_empty_string(raw.get("run_id")):
        _add(
            errors,
            "receipt_export_run_mismatch",
            "$.receipts_export.run_id",
            "收据导出的 run_id 必须与台账 run_id 完全一致。",
        )
    receipts = raw.get("receipts")
    if not isinstance(receipts, list):
        _add(errors, "invalid_receipts", "$.receipts_export.receipts", "receipts 必须是数组。")
        return {}

    index: dict[str, dict[str, Any]] = {}
    for position, receipt in enumerate(receipts):
        path = f"$.receipts_export.receipts[{position}]"
        if not isinstance(receipt, dict):
            _add(errors, "receipt_not_object", path, "收据必须是对象。")
            continue
        _reject_extra_fields(receipt, RECEIPT_FIELDS, path, errors)
        receipt_id = receipt.get("receipt_id")
        if not _non_empty_string(receipt_id):
            _add(
                errors, "invalid_receipt_id", f"{path}.receipt_id", "receipt_id 必须是非空字符串。"
            )
            continue
        receipt_id = receipt_id.strip()
        if receipt_id in index:
            _add(
                errors,
                "duplicate_receipt_id",
                f"{path}.receipt_id",
                f"receipt_id 重复：{receipt_id}",
            )
            continue
        locators = receipt.get("locators")
        if not isinstance(locators, list) or any(not _non_empty_string(item) for item in locators):
            _add(
                errors,
                "invalid_receipt_locators",
                f"{path}.locators",
                "locators 必须是非空字符串组成的数组；数组可以为空，但不能含空定位。",
            )
        index[receipt_id] = receipt
    return index


def _validate_receipt_map(
    raw: object,
    run_id: str | None,
    errors: list[dict[str, Any]],
) -> dict[str, str]:
    """Read the externally generated source_id -> receipt_id binding."""
    if not isinstance(raw, dict):
        _add(errors, "invalid_receipt_map", "$.receipt_map", "receipt-map 必须是对象。")
        return {}
    _reject_extra_fields(raw, RECEIPT_MAP_FIELDS, "$.receipt_map", errors)
    if raw.get("run_id") != run_id or not _non_empty_string(raw.get("run_id")):
        _add(
            errors,
            "receipt_map_run_mismatch",
            "$.receipt_map.run_id",
            "receipt-map 的 run_id 必须与台账 run_id 完全一致。",
        )
    if raw.get("match_method") != "locator_unique":
        _add(
            errors,
            "invalid_receipt_map_method",
            "$.receipt_map.match_method",
            "当前证据导出映射必须标记 match_method=locator_unique；"
            "无唯一匹配的 source_id 不得写入映射。",
        )
    if raw.get("requires_human_review") is not True:
        _add(
            errors,
            "invalid_receipt_map_review",
            "$.receipt_map.requires_human_review",
            "requires_human_review 必须为 true；该映射仍需人工复核，不代表复核已经完成。",
        )
    mapping = raw.get("source_id_to_receipt_id")
    if not isinstance(mapping, dict):
        _add(
            errors,
            "invalid_receipt_map",
            "$.receipt_map.source_id_to_receipt_id",
            "source_id_to_receipt_id 必须是对象。",
        )
        return {}
    normalized: dict[str, str] = {}
    for source_id, receipt_id in mapping.items():
        path = f"$.receipt_map.source_id_to_receipt_id.{source_id}"
        if not _non_empty_string(source_id) or not _non_empty_string(receipt_id):
            _add(
                errors,
                "invalid_receipt_map_entry",
                path,
                "source_id 和 receipt_id 都必须是非空字符串。",
            )
            continue
        normalized[source_id.strip()] = receipt_id.strip()
    return normalized


def _receipt_problems(
    receipt: dict[str, Any] | None,
    *,
    receipt_id: str | None,
    run_id: str | None,
    ref_locator: object,
    relevance_status: object,
) -> list[tuple[str, str]]:
    problems: list[tuple[str, str]] = []
    if receipt is None:
        if receipt_id is None:
            problems.append(
                ("missing_receipt_map", "外部 receipt-map 没有为该 source_id 提供 receipt_id。")
            )
        else:
            problems.append(("receipt_not_found", "本 run 成功收据中不存在映射给出的 receipt_id。"))
    else:
        if receipt.get("run_id") != run_id or not _non_empty_string(receipt.get("run_id")):
            problems.append(("receipt_run_mismatch", "收据不属于台账声明的本 run。"))
        if not _non_empty_string(receipt.get("response_sha256")):
            problems.append(("missing_response_hash", "收据缺少 response_sha256。"))
        if receipt.get("access_scope") not in FULL_TEXT_SCOPES:
            problems.append(
                (
                    "access_scope_not_allowed",
                    "只有 provision_excerpt/full_text/content_excerpt 可支持确定命题；"
                    "搜索摘要、元数据、仅定位及其他未知范围均不够。",
                )
            )
    if not _non_empty_string(ref_locator):
        problems.append(("missing_reference_locator", "每个引用都必须有条款、页码或段落定位。"))
    if relevance_status != "direct":
        problems.append(
            (
                "relevance_not_direct",
                "复核者未将引用标为 direct；确定结论不能使用 indirect/unrelated/unknown，"
                "unknown 命题如保留该弱引用则必须披露。",
            )
        )
    return problems


def _hash_matches(expected: object, actual_hex: str) -> bool:
    if not isinstance(expected, str):
        return False
    normalized = expected.strip().lower()
    if normalized.startswith("sha256:"):
        normalized = normalized[len("sha256:") :]
    return normalized == actual_hex.lower()


def validate_ledger(
    data: object,
    *,
    receipt_export: object = None,
    receipt_map_export: object = None,
    research: bool = False,
    actual_delivery_sha256: str | None = None,
) -> dict[str, Any]:
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []

    if not isinstance(data, dict):
        _add(errors, "invalid_top_level", "$", "顶层必须是 JSON 对象。")
        return _result(errors, warnings, 0, 0, [], research=research)

    _reject_extra_fields(data, TOP_LEVEL_FIELDS, "$", errors)
    run_id = _required_text(data, "run_id", "$", errors)
    _required_text(data, "delivery_path", "$", errors)
    _required_text(data, "delivery_sha256", "$", errors)

    sources = data.get("sources")
    if "sources" not in data:
        _add(errors, "missing_sources", "$.sources", "sources 是必填数组。")
        sources = []
    elif not isinstance(sources, list):
        _add(errors, "invalid_sources", "$.sources", "sources 必须是数组。")
        sources = []

    claims = data.get("claims")
    if "claims" not in data:
        _add(errors, "missing_claims", "$.claims", "claims 是必填数组。")
        claims = []
    elif not isinstance(claims, list):
        _add(errors, "invalid_claims", "$.claims", "claims 必须是数组。")
        claims = []

    for optional_list in ("gaps", "failed_attempts"):
        if optional_list in data and not isinstance(data[optional_list], list):
            _add(errors, "invalid_field", f"$.{optional_list}", "必须是数组。")
    if "report_text" in data and not isinstance(data["report_text"], str):
        _add(errors, "invalid_report_text", "$.report_text", "report_text 必须是字符串。")
    elif _non_empty_string(data.get("report_text")):
        _add(
            warnings,
            "report_text_not_checked",
            "$.report_text",
            "提供了 report_text，但脚本不理解或扫描正文；措辞一致性须由显式复核负责。",
        )

    if research and receipt_export is None:
        _add(errors, "research_receipts_required", "$", "--research 模式必须提供 receipts 导出。")
    if research and receipt_map_export is None:
        _add(
            errors,
            "research_receipt_map_required",
            "$",
            "--research 模式必须提供运行证据导出器生成的 receipt-map。",
        )
    if research and not sources:
        _add(errors, "research_sources_required", "$.sources", "正式研究台账至少需要一个来源。")
    if research and not claims:
        _add(errors, "research_claims_required", "$.claims", "正式研究台账至少需要一个命题。")

    receipts = (
        _validate_receipt_export(receipt_export, run_id, errors)
        if receipt_export is not None
        else {}
    )
    receipt_map = (
        _validate_receipt_map(receipt_map_export, run_id, errors)
        if receipt_map_export is not None
        else {}
    )

    source_ids: set[str] = set()
    for index, source in enumerate(sources):
        path = f"$.sources[{index}]"
        if not isinstance(source, dict):
            _add(errors, "source_not_object", path, "来源必须是对象。")
            continue
        _reject_extra_fields(source, SOURCE_FIELDS, path, errors)
        source_id = _required_text(source, "id", path, errors)
        if source_id is not None:
            if source_id in source_ids:
                _add(errors, "duplicate_source_id", f"{path}.id", f"来源 ID 重复：{source_id}")
            source_ids.add(source_id)
        _required_text(source, "title", path, errors)
        _required_text(source, "locator", path, errors)

    for source_id in sorted(set(receipt_map) - source_ids):
        _add(
            warnings,
            "receipt_map_unused_source",
            "$.receipt_map.source_id_to_receipt_id",
            f"receipt-map 含 ledger 未声明且未被引用的 source_id：{source_id}",
        )

    delivery_matches = True
    if actual_delivery_sha256 is None:
        if research:
            _add(
                errors,
                "research_delivery_required",
                "$.delivery_sha256",
                "--research 模式必须用 --delivery 提供实际交付文件。",
            )
    elif not _hash_matches(data.get("delivery_sha256"), actual_delivery_sha256):
        delivery_matches = False
        _add(
            errors,
            "delivery_hash_mismatch",
            "$.delivery_sha256",
            "实际交付文件 SHA256 与台账不一致；交付内容变化后必须重建台账。",
        )

    claim_ids: set[str] = set()
    normalized_claims: list[dict[str, Any]] = []
    for index, claim in enumerate(claims):
        path = f"$.claims[{index}]"
        if not isinstance(claim, dict):
            _add(errors, "claim_not_object", path, "命题必须是对象。")
            continue
        _reject_extra_fields(claim, CLAIM_FIELDS, path, errors)
        claim_id = _required_text(claim, "id", path, errors) or f"index-{index}"
        if claim_id in claim_ids:
            _add(errors, "duplicate_claim_id", f"{path}.id", f"命题 ID 重复：{claim_id}")
        claim_ids.add(claim_id)
        _required_text(claim, "text", path, errors)
        delivery_locator = _required_text(claim, "delivery_locator", path, errors)
        claim_type = claim.get("claim_type")
        if not isinstance(claim_type, str) or claim_type not in CLAIM_TYPES:
            _add(
                errors,
                "invalid_claim_type",
                f"{path}.claim_type",
                "claim_type 必须是 material/user_assertion/assumption/inference 之一。",
                claim_id=claim_id,
            )
        status = claim.get("support_status")
        if not isinstance(status, str) or status not in SUPPORT_STATUSES:
            _add(
                errors,
                "invalid_support_status",
                f"{path}.support_status",
                "support_status 必须是 unknown/supported/contradicted/mixed 之一。",
                claim_id=claim_id,
            )
            status = "unknown"

        wording = claim.get("wording")
        wording_status: Any = None
        if wording is None:
            if status == "unknown" or claim_type == "assumption":
                _add(
                    errors,
                    "wording_status_required",
                    f"{path}.wording.status",
                    "unknown/assumption 必须显式填写 wording.status=qualified；"
                    "脚本不会从正文推断确定性语气。",
                    claim_id=claim_id,
                )
        elif not isinstance(wording, dict):
            _add(errors, "invalid_wording", f"{path}.wording", "wording 必须是对象。")
        else:
            _reject_extra_fields(wording, WORDING_FIELDS, f"{path}.wording", errors)
            wording_status = wording.get("status")
            if not isinstance(wording_status, str) or wording_status not in WORDING_STATUSES:
                _add(
                    errors,
                    "invalid_wording_status",
                    f"{path}.wording.status",
                    "wording.status 必须是 qualified/categorical/verified/"
                    "authority_confirmed 之一。",
                    claim_id=claim_id,
                )
            elif (
                status == "unknown" or claim_type == "assumption"
            ) and wording_status != "qualified":
                _add(
                    errors,
                    "unverified_certain_wording",
                    f"{path}.wording.status",
                    "unknown 或 assumption 不得使用 categorical/verified/authority_confirmed 措辞；"
                    "必须改为限定、待核验或假设语气。",
                    claim_id=claim_id,
                )

        refs = claim.get("source_refs")
        if not isinstance(refs, list):
            _add(errors, "invalid_source_refs", f"{path}.source_refs", "source_refs 必须是数组。")
            refs = []
        if status in DETERMINATE_STATUSES and not refs:
            _add(
                errors,
                "missing_claim_source_refs",
                f"{path}.source_refs",
                "supported/contradicted/mixed 至少需要一条本 run 收据引用；否则只能为 unknown。",
                claim_id=claim_id,
            )

        blocking = not refs or not delivery_locator or not delivery_matches
        for ref_index, ref in enumerate(refs):
            ref_path = f"{path}.source_refs[{ref_index}]"
            if not isinstance(ref, dict):
                _add(
                    errors, "source_ref_not_object", ref_path, "引用必须是对象。", claim_id=claim_id
                )
                blocking = True
                continue
            _reject_extra_fields(ref, REF_FIELDS, ref_path, errors)
            source_id = ref.get("source_id")
            if not _non_empty_string(source_id):
                _add(errors, "invalid_source_ref", f"{ref_path}.source_id", "source_id 必须非空。")
                blocking = True
                source_id = None
            elif source_id.strip() not in source_ids:
                _add(
                    errors,
                    "unknown_source_reference",
                    f"{ref_path}.source_id",
                    f"引用了 sources 中不存在的 source_id：{source_id}",
                    claim_id=claim_id,
                )
                blocking = True
                source_id = source_id.strip()
            else:
                source_id = source_id.strip()
            receipt_id = receipt_map.get(source_id) if source_id else None
            relevance = ref.get("relevance_status")
            if not isinstance(relevance, str) or relevance not in RELEVANCE_STATUSES:
                _add(
                    errors,
                    "invalid_relevance_status",
                    f"{ref_path}.relevance_status",
                    "relevance_status 必须是 direct/indirect/unrelated/unknown 之一。",
                    claim_id=claim_id,
                )
                blocking = True
            receipt = receipts.get(receipt_id) if receipt_id else None
            problems = _receipt_problems(
                receipt,
                receipt_id=receipt_id,
                run_id=run_id,
                ref_locator=ref.get("locator"),
                relevance_status=relevance,
            )
            for code, message in problems:
                if status == "unknown":
                    _add(
                        warnings,
                        code,
                        ref_path,
                        f"unknown 命题保留弱证据/缺口：{message}",
                        claim_id=claim_id,
                    )
                else:
                    _add(errors, code, ref_path, message, claim_id=claim_id)
                    blocking = True

        if status == "unknown":
            if not refs:
                _add(
                    warnings,
                    "claim_without_receipt",
                    f"{path}.source_refs",
                    "该命题没有收据引用；只能作为 unknown 并在交付中披露，不得宣称已核验。",
                    claim_id=claim_id,
                )
            _add(
                warnings,
                "unknown_claim_disclosure",
                path,
                "unknown 必须在正文中明确披露；脚本不能证明正文已经一致披露。",
                claim_id=claim_id,
            )
        elif blocking:
            _add(
                errors,
                "determinate_status_not_supported",
                path,
                f"{status} 缺少满足条件的本 run 证据或交付绑定；应降级 unknown 并披露。",
                claim_id=claim_id,
            )

        effective = "unknown" if status in DETERMINATE_STATUSES and blocking else status
        normalized_claims.append(
            {
                "id": claim_id,
                "claim_type": claim_type,
                "declared_support_status": claim.get("support_status"),
                "effective_support_status": effective,
                "wording_status": wording_status,
            }
        )

    return _result(
        errors,
        warnings,
        len(sources),
        len(claims),
        normalized_claims,
        research=research,
    )


def _result(
    errors: list[dict[str, Any]],
    warnings: list[dict[str, Any]],
    source_count: int,
    claim_count: int,
    claims: list[dict[str, Any]],
    *,
    research: bool,
) -> dict[str, Any]:
    status_counts = {name: 0 for name in sorted(SUPPORT_STATUSES)}
    for claim in claims:
        status = claim.get("effective_support_status")
        if status in status_counts:
            status_counts[status] += 1
    return {
        "ok": not errors,
        "research_mode": research,
        "summary": {
            "sources": source_count,
            "claims": claim_count,
            "errors": len(errors),
            "warnings": len(warnings),
            "effective_status_counts": status_counts,
        },
        "errors": errors,
        "warnings": warnings,
        "claims": claims,
        "scope": SCOPE,
    }


def _write_json(output: Path | None, payload: dict[str, Any]) -> None:
    rendered = json.dumps(payload, ensure_ascii=False, indent=2) + "\n"
    if output is None:
        sys.stdout.write(rendered)
    else:
        output.write_text(rendered, encoding="utf-8")


def _read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("ledger", type=Path, help="新契约 ledger.json")
    parser.add_argument("--receipts", type=Path, help="本 run 成功收据导出 receipt-export.json")
    parser.add_argument(
        "--receipt-map",
        type=Path,
        help="运行证据导出器生成的 {run_id, source_id_to_receipt_id} JSON；不是模型台账字段",
    )
    parser.add_argument("--delivery", type=Path, help="实际交付文件；提供时计算并核对 SHA256")
    parser.add_argument(
        "--research", action="store_true", help="显式研究模式：必须提供 --receipts 与 --delivery"
    )
    parser.add_argument("--output", type=Path, help="将结果 JSON 写入指定文件而不是标准输出")
    args = parser.parse_args(argv)

    try:
        data = _read_json(args.ledger)
        receipt_export = _read_json(args.receipts) if args.receipts is not None else None
        receipt_map_export = _read_json(args.receipt_map) if args.receipt_map is not None else None
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        payload = {
            "ok": False,
            "summary": {"sources": 0, "claims": 0, "errors": 1, "warnings": 0},
            "errors": [{"code": "input_error", "path": str(args.ledger), "message": str(exc)}],
            "warnings": [],
            "scope": SCOPE,
        }
        try:
            _write_json(args.output, payload)
        except OSError as write_exc:
            print(f"无法写入结果：{write_exc}", file=sys.stderr)
        return 2

    actual_delivery_sha256 = None
    if args.delivery is not None:
        try:
            actual_delivery_sha256 = hashlib.sha256(args.delivery.read_bytes()).hexdigest()
        except OSError as exc:
            print(f"无法读取交付文件：{exc}", file=sys.stderr)
            return 2

    result = validate_ledger(
        data,
        receipt_export=receipt_export,
        receipt_map_export=receipt_map_export,
        research=args.research,
        actual_delivery_sha256=actual_delivery_sha256,
    )
    if args.delivery is not None:
        result["delivery"] = {
            "path": str(args.delivery),
            "sha256": f"sha256:{actual_delivery_sha256}",
            "hash_checked": True,
        }
    try:
        _write_json(args.output, result)
    except OSError as exc:
        print(f"无法写入结果：{exc}", file=sys.stderr)
        return 2
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
