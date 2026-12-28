"""法律案件看板 — 服务层。

职责（设计 §3.4 / 工作台存储统一 §5.2）：`workbench-data.json` 读写（复用核心
信封校验、`workbench_write_lock` 与 `write_envelope_atomic`）、编号分配、
资料树扫描（文件事实现算不落盘）、导入对账。
**事务在本层；规则在 domain；HTTP 状态码在 api**——本层不 import FastAPI。

## 并发控制（P3 起委托核心）

并发写者（文件管理 / PATCH / 归档等）都走 load→modify→save；不加锁会互相覆盖
（丢字段）。写锁统一用核心 `prismclaw.infra.workbench_store.workbench_write_lock`，
key 为工作区目录（resolve 后），与核心受控写入通道 `PUT /workspaces/{id}/workbench-meta`
互斥；legal 不再自持锁字典与原子写实现（减法：同一套机制只留一份）。
已知边界（设计 §7 R1）：进程内锁在多 worker 部署下不互斥，需升级文件锁，当前单进程。

## 为什么 async 端点要用 asyncio.to_thread 包本层

本层是同步 IO（读写文件、扫目录），直接在 async 端点里跑会阻塞事件循环；
api 层统一 `await asyncio.to_thread(...)` 调进来（§3.4「不阻塞事件循环」）。

## 路径方言（§4.5 硬规则）

- 本层 `path` 一律 API 口径（`materials/合同.pdf`），拼 `project/` 只发生在
  组装 AI 任务文本处（前端 §5.3/§5.6），本层不转换。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from pydantic import ValidationError

from prismclaw.infra.workbench_store import (
    envelope_path,
    scan_envelopes,
    workbench_write_lock,
    write_envelope_atomic,
)
from prismclaw.infra.workspace_paths import resolve_user_root, resolve_workspace_dir
from prismclaw.schema.content.workbench import (
    ENVELOPE_SCHEMA_VERSION,
    EnvelopeValidationError,
    validate_envelope,
)

from ..domain.case import (
    CURRENT_SCHEMA_VERSION,
    HANDOFF_STATUSES,
    HANDOFF_TASKS,
    CaseData,
    CaseEnvelope,
    CaseValidationError,
    CreateCaseInput,
    Material,
    ReconcileInput,
    RunRecord,
    case_counts,
    degrade_corrupt_entries,
    merge_corrupt_entries,
    next_sequence_id,
    validate_case_id,
    validate_case_name,
    validate_dir_path,
    validate_file_name,
    validate_patch,
    validate_run_record_id,
    validation_summary,
)

# ── 状态异常（api 层映射 HTTP 状态码） ──────────────────────────


class CaseNotFound(Exception):
    """案件/条目不存在或元数据不可读（→ 404）。"""


class CaseExistsError(Exception):
    """同 id 已有信封（→ 409，前端转"续传"模式）。"""


class CaseArchivedError(Exception):
    """案件已归档，legal 写接口拒写（→ 409，§5.5 只冻结业务写入）。"""


class CaseReadOnlyError(Exception):
    """data.schemaVersion 未知更高 → 只读 + 请升级（→ 409，§4.1 容错）。"""


class CaseConflictError(Exception):
    """状态冲突（→ 409）：重复归档 / 未归档就恢复。"""


# ── 基础 IO ────────────────────────────────────────────────────


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _ws_dir(user_id: str, case_id: str) -> Path:
    return resolve_workspace_dir(user_id, case_id)


def _parse_envelope(raw: Any, case_id: str) -> CaseEnvelope:
    """把已解析的信封 JSON 收敛为 legal 强类型 `CaseEnvelope`（三阶段，纯内存）。

    1. 核心 `validate_envelope`：外层信封契约（严格 schemaVersion int、id/domain、
       name strip/≤200/无 Cc、data 为 dict），与核心受控写入通道同一口径；
    2. `degrade_corrupt_entries`：只降级 `data` 内损坏的模型数组条目到
       `data.corruptEntries`（§4.1 容错，整案不崩）；
    3. `CaseEnvelope.model_validate`：legal 私有 `CaseData` 强类型校验。

    任一阶段失败 / `id` 与目录不一致 → :class:`CaseNotFound`（列表跳过、详情 404）。
    """
    if not isinstance(raw, dict):
        raise CaseNotFound("案件元数据必须是 JSON 对象")
    try:
        validate_envelope(raw)
    except EnvelopeValidationError as exc:
        raise CaseNotFound(f"案件元数据不符合信封契约：{exc.message}") from exc
    corrupt: dict[str, list[dict[str, Any]]] = {}
    if isinstance(raw.get("data"), dict):
        clean_data, corrupt = degrade_corrupt_entries(raw["data"])
        raw = {**raw, "data": clean_data}
    try:
        env = CaseEnvelope.model_validate(raw)
    except ValidationError as exc:
        raise CaseNotFound(f"案件元数据损坏：{validation_summary(exc)}") from exc
    for field, entries in corrupt.items():
        env.data.corruptEntries.setdefault(field, []).extend(entries)
    if env.id != case_id:
        raise CaseNotFound(f"案件元数据 id 与目录不一致：{env.id!r} != {case_id!r}")
    return env


def _load_envelope(user_id: str, case_id: str) -> CaseEnvelope | None:
    """读单个案件信封。文件不存在 → None（并发删除 / 未完成导入）；
    文件不可读 / JSON 损坏 / 信封非法 / id 不一致 → :class:`CaseNotFound`。
    """
    try:
        raw = json.loads(envelope_path(_ws_dir(user_id, case_id)).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as exc:
        raise CaseNotFound(f"案件元数据不可读：{exc}") from exc
    return _parse_envelope(raw, case_id)


def _save_envelope(user_id: str, case_id: str, env: CaseEnvelope) -> None:
    """原子写信封：刷新 `updatedAt` 后委托核心 `write_envelope_atomic`
    （同目录临时文件 + `os.replace`，`model_dump()` 经 extra=allow 保留未知字段）。
    """
    env.updatedAt = _now()
    write_envelope_atomic(_ws_dir(user_id, case_id), env)


def _require_legal(env: CaseEnvelope) -> None:
    """一个工作区只属于一个域（§4.7）：非 legal 信封对本域接口即"案件不存在"。"""
    if env.domain != "legal":
        raise CaseNotFound("该工作区不是法律案件")


def _assert_schema_current(env: CaseEnvelope) -> None:
    """任一 schema 版本高于本端可处理版本 → 只读 + 请升级（不隐藏不硬写）。

    - 信封外层 `schemaVersion` 对照核心 `ENVELOPE_SCHEMA_VERSION`（核心契约）；
    - 域 `data.schemaVersion` 对照 legal `CURRENT_SCHEMA_VERSION`（§4.6 版本分治）。
    """
    if env.schemaVersion > ENVELOPE_SCHEMA_VERSION:
        raise CaseReadOnlyError("工作台信封版本过高，请升级客户端后再编辑")
    if env.data.schemaVersion > CURRENT_SCHEMA_VERSION:
        raise CaseReadOnlyError("案件数据 schema 版本过高，请升级客户端后再编辑")


def _assert_writable(env: CaseEnvelope) -> None:
    """写接口前置校验：先查版本（只读态优先于归档态），再查 archived 拒写。"""
    _assert_schema_current(env)
    if env.status == "archived":
        raise CaseArchivedError("案件已归档，写操作被禁用")


# ── 文件事实与资料树扫描（§4.2 / §5.1） ─────────────────────────


def _file_fact(ws: Path, rel: str) -> dict[str, Any]:
    """文件事实（size/mtime/exists）读取时现算，不落盘（§4.2）。

    path 越出工作区（`../`、绝对化等）按"文件缺失"处理——不给越界路径做 stat。
    """
    try:
        target = (ws / rel).resolve()
        if not target.is_relative_to(ws.resolve()):
            return {"exists": False, "size": None, "mtime": None}
        stat = target.stat()
    except OSError:
        return {"exists": False, "size": None, "mtime": None}
    mtime = datetime.fromtimestamp(stat.st_mtime).isoformat(timespec="seconds")
    return {"exists": True, "size": stat.st_size, "mtime": mtime}


def _scan_material_files(ws: Path) -> list[str]:
    """递归扫 `materials/` 得实际文件树——路径为权威（§5.1 恢复步骤①）。"""
    root = ws / "materials"
    if not root.is_dir():
        return []
    return [path.relative_to(ws).as_posix() for path in sorted(root.rglob("*")) if path.is_file()]


def _folder_of(rel: str) -> str:
    """`materials/合同/x.pdf` → `合同`；根级文件 → ""。"""
    parts = rel.split("/")
    return parts[1] if len(parts) > 2 else ""


def _material_file_exists(ws: Path, rel: str) -> bool:
    """资料 path 合法性（§6.1 POST：path 必须已存在于 materials/ 下，否则 400）。"""
    if not rel.startswith("materials/") or ".." in Path(rel).parts:
        return False
    return (ws / rel).is_file()


# ── 文件管理（v9.3 目录树：目录权威在 fs，registry 只存业务引用） ──


def _scan_material_dirs(ws: Path) -> list[str]:
    """递归扫 `materials/` 下全部目录（相对 materials/ 的 posix 路径，排序）。

    与 `_scan_material_files` 同口径：fs 是目录权威（reconcile 同此约定），
    空目录也能进树——mkdir 的持久化载体。
    """
    root = ws / "materials"
    if not root.is_dir():
        return []
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*") if path.is_dir())


def _contained(ws: Path, target: Path) -> bool:
    """target resolve 后必须仍在 `materials/` 内（containment 兜底，防越界）。"""
    try:
        return target.resolve().is_relative_to((ws / "materials").resolve())
    except OSError:
        return False


def _require_writable_env(user_id: str, case_id: str) -> CaseEnvelope:
    """写路径公共前置：信封存在 + legal + 可写（版本/归档）。"""
    env = _load_envelope(user_id, case_id)
    if env is None:
        raise CaseNotFound("案件不存在")
    _require_legal(env)
    _assert_writable(env)
    return env


def _find_material(env: CaseEnvelope, material_id: str) -> Material:
    for item in env.data.materials:
        if item.id == material_id:
            return item
    raise CaseNotFound(f"资料不存在：{material_id}")


def list_material_dirs(user_id: str, case_id: str) -> list[str]:
    """目录树清单（只读）：信封口径与详情一致（不存在/异域 → 404）。"""
    env = _load_envelope(user_id, case_id)
    if env is None:
        raise CaseNotFound("案件不存在")
    _require_legal(env)
    return _scan_material_dirs(_ws_dir(user_id, case_id))


def create_material_dir(user_id: str, case_id: str, path: str) -> list[str]:
    """新建目录（v9.3「新建文件夹」）：同路径已存在（含同名文件）→ 409。

    `path` 相对 `materials/`；父目录缺失时随建（API 调用方本应选已有父级，
    深路径直传也不算错误）。返回最新目录清单。
    """
    rel = validate_dir_path(path)
    with workbench_write_lock(_ws_dir(user_id, case_id)):
        _require_writable_env(user_id, case_id)
        ws = _ws_dir(user_id, case_id)
        target = ws / "materials" / rel
        if not _contained(ws, target):
            raise CaseValidationError(f"非法目录路径：{path!r}")
        if target.exists():
            raise CaseConflictError(f"目录已存在：{rel}")
        target.mkdir(parents=True, exist_ok=True)
        return _scan_material_dirs(ws)


def rename_material_dir(user_id: str, case_id: str, path: str, new_name: str) -> list[str]:
    """目录重命名（v9.3 树行内重命名）：物理改名 + 该目录下全部登记 path 同步。

    只改叶子名（父路径不变）；同级冲突 → 409；目录不存在 → 409。
    """
    rel = validate_dir_path(path)
    name = validate_file_name(new_name)
    parent_rel = rel.rsplit("/", 1)[0] if "/" in rel else ""
    new_rel = f"{parent_rel}/{name}" if parent_rel else name
    with workbench_write_lock(_ws_dir(user_id, case_id)):
        env = _require_writable_env(user_id, case_id)
        ws = _ws_dir(user_id, case_id)
        old = ws / "materials" / rel
        if not old.is_dir():
            raise CaseConflictError(f"目录不存在：{rel}")
        new = old.parent / name
        if new == old:
            return _scan_material_dirs(ws)
        if not _contained(ws, new):
            raise CaseValidationError(f"非法目录名：{new_name!r}")
        if new.exists():
            raise CaseConflictError(f"同级已存在：{name}")
        old.rename(new)
        # 登记材料 path 前缀同步（M/E 引用按 id，不动）
        old_prefix = f"materials/{rel}/"
        new_prefix = f"materials/{new_rel}/"
        for material in env.data.materials:
            if material.path.startswith(old_prefix):
                material.path = new_prefix + material.path[len(old_prefix) :]
                material.folder = _folder_of(material.path)
        _save_envelope(user_id, case_id, env)
    return _scan_material_dirs(ws)


def rename_material_file(
    user_id: str, case_id: str, material_id: str, new_name: str
) -> dict[str, Any]:
    """文件重命名（v9.3 内联重命名）：物理改名 + `path/folder` 同步。

    磁盘文件缺失（未对账的登记）→ 409 提示先对账；同目录同名 → 409。
    """
    name = validate_file_name(new_name)
    with workbench_write_lock(_ws_dir(user_id, case_id)):
        env = _require_writable_env(user_id, case_id)
        material = _find_material(env, material_id)
        ws = _ws_dir(user_id, case_id)
        old = ws / material.path
        if not old.is_file():
            raise CaseConflictError("文件不在磁盘上，请先「续传 · 对账」后再重命名")
        new = old.parent / name
        if new != old:
            if new.exists():
                raise CaseConflictError(f"同目录已存在同名文件：{name}")
            old.rename(new)
            material.path = new.relative_to(ws).as_posix()
            material.folder = _folder_of(material.path)
            _save_envelope(user_id, case_id, env)
    return _detail_payload(user_id, case_id, env)


def move_material_file(
    user_id: str, case_id: str, material_id: str, target_dir: str
) -> dict[str, Any]:
    """移动文件到目录（v9.3 移动/拖拽落点）：物理移动 + `path/folder` 同步。

    `target_dir` 为空串 = `materials/` 根；目标目录不存在 → 409；
    目标已有同名文件 → 409（不覆盖）。
    """
    rel = validate_dir_path(target_dir) if target_dir.strip() else ""
    with workbench_write_lock(_ws_dir(user_id, case_id)):
        env = _require_writable_env(user_id, case_id)
        material = _find_material(env, material_id)
        ws = _ws_dir(user_id, case_id)
        old = ws / material.path
        if not old.is_file():
            raise CaseConflictError("文件不在磁盘上，请先「续传 · 对账」后再移动")
        root = ws / "materials"
        dest_dir = root / rel if rel else root
        if not _contained(ws, dest_dir):
            raise CaseValidationError(f"非法目录路径：{target_dir!r}")
        if rel and not dest_dir.is_dir():
            raise CaseConflictError(f"目标目录不存在：{rel}")
        new = dest_dir / old.name
        if new != old:
            if new.exists():
                raise CaseConflictError(f"目标目录已存在同名文件：{old.name}")
            old.rename(new)
            material.path = f"materials/{rel}/{old.name}" if rel else f"materials/{old.name}"
            material.folder = _folder_of(material.path)
            _save_envelope(user_id, case_id, env)
    return _detail_payload(user_id, case_id, env)


def _detail_payload(user_id: str, case_id: str, env: CaseEnvelope) -> dict[str, Any]:
    """CaseDetail = 信封 + data（materials 附文件事实 + 降级条目合并回数组）+ derived。"""
    ws = _ws_dir(user_id, case_id)
    data = env.data.model_dump()
    merge_corrupt_entries(data)  # 单条目损坏：降级 raw 回数组并打 corrupt 标记
    for material in data["materials"]:
        if material.get("corrupt"):
            continue  # 降级条目不是 Material 形状，没有可 stat 的 path
        material["file"] = _file_fact(ws, str(material["path"]))
    return {
        "schemaVersion": env.schemaVersion,
        "id": env.id,
        "domain": env.domain,
        "name": env.name,
        "status": env.status,
        "owner": env.owner,
        "createdAt": env.createdAt,
        "updatedAt": env.updatedAt,
        "archivedAt": env.archivedAt,
        "data": data,
        "derived": {"counts": case_counts(env.data)},
    }


def _next_run_record_id(env: CaseEnvelope) -> str:
    return next_sequence_id([rec.id for rec in env.data.runRecords], "R", 0)


# ── 看板列表（§6.1 GET 行） ────────────────────────────────────


def list_cases(user_id: str, status: str | None, q: str | None) -> list[dict[str, Any]]:
    """看板列表：核心 `scan_envelopes(domain="legal")` 统一扫目录 / 过滤保留名 /
    加载四态，域内再做 `case-<8hex>` 形状裁决与 legal 强类型解析。

    损坏 / id 不一致 / 非案件形状的条目静默跳过——单条损坏不能让整个看板崩
    （§4.1 容错；corruptEntries 降级只作用于可解析信封的 data 数组条目）。
    排序按 id 升序，保持与历史 `sorted(root.iterdir())` 一致的确定顺序。
    """
    root = resolve_user_root(user_id)
    try:
        scanned = sorted(scan_envelopes(root, domain="legal"), key=lambda entry: entry.id)
    except OSError:
        # user_root 在扫描瞬间被删 / 权限变化（TOCTOU）：看板返回空列表而非 500，
        # 与旧实现直接捕获 iterdir OSError 的语义保持一致。
        return []
    items: list[dict[str, Any]] = []
    for entry in scanned:
        if entry.raw is None:
            continue
        try:
            validate_case_id(entry.id)
            env = _parse_envelope(entry.raw, entry.id)
        except (CaseValidationError, CaseNotFound):
            continue
        if status is not None and env.status != status:
            continue
        if q and q.casefold() not in env.name.casefold():
            continue
        items.append(
            {
                "id": env.id,
                "name": env.name,
                "status": env.status,
                "cause": env.data.cause,
                "stage": env.data.stage,
                "updatedAt": env.updatedAt,
                "counts": case_counts(env.data),
            }
        )
    return items


# ── 详情（§6.1 GET /{caseId} 行） ──────────────────────────────


def get_case(user_id: str, case_id: str) -> dict[str, Any]:
    """元数据 + 扫 materials/ 文件事实（现算不落盘）+ 派生 counts。"""
    env = _load_envelope(user_id, case_id)
    if env is None:
        raise CaseNotFound("案件不存在")
    _require_legal(env)
    return _detail_payload(user_id, case_id, env)


# ── 导入第 ③ 步 / 新建空案件（§5.1、§6.1 POST 行） ─────────────


def create_case(user_id: str, payload: CreateCaseInput) -> dict[str, Any]:
    """写元数据 = 提交标记。

    - 同 id 已有信封 → 409（前端转"续传"模式走 reconcile）；
    - `materials[].path` 必须已存在于 materials/ 下，否则 400；
    - 工作区目录不存在（跳过了第 ① 步）→ 404，**不代建目录**——核心
      workspaces.json 不知情的目录是幽灵工作区。
    """
    case_id = validate_case_id(payload.id)
    name = validate_case_name(payload.name)
    with workbench_write_lock(_ws_dir(user_id, case_id)):
        if _load_envelope(user_id, case_id) is not None:
            raise CaseExistsError("案件已存在（续传请走 reconcile）")
        ws = _ws_dir(user_id, case_id)
        if not ws.is_dir():
            raise CaseNotFound("案件工作区不存在，请先创建工作区（导入第 ① 步）")
        now = _now()
        materials: list[Material] = []
        for item in payload.materials:
            if not _material_file_exists(ws, item.path):
                raise CaseValidationError(f"资料文件不存在或不在 materials/ 下：{item.path}")
            materials.append(
                Material(
                    id=next_sequence_id([m.id for m in materials], "M", 3),
                    path=item.path,
                    folder=item.folder or _folder_of(item.path),
                    source=item.source,
                    receivedAt=item.receivedAt or now,
                    note=item.note,
                )
            )
        import_record = RunRecord(
            id="R1",
            kind="import",
            payload={
                "uploaded": [
                    {"path": m.path, "originalName": Path(m.path).name} for m in materials
                ],
                "skipped": [],
                "registered": len(materials),
                "unreconciled": [],
            },
            createdAt=now,
        )
        data = CaseData(
            cause=payload.cause,
            caseType=payload.caseType,
            caseNo=payload.caseNo,
            court=payload.court,
            partyRole=payload.partyRole,
            client=payload.client,
            parties=payload.parties,
            stage=payload.stage,
            claimAmount=payload.claimAmount,
            materials=materials,
            runRecords=[import_record],
        )
        env = CaseEnvelope(
            schemaVersion=ENVELOPE_SCHEMA_VERSION,
            id=case_id,
            domain="legal",
            name=name,
            status="active",
            owner=user_id,
            createdAt=now,
            updatedAt=now,
            archivedAt=None,
            data=data,
        )
        _save_envelope(user_id, case_id, env)
    return _detail_payload(user_id, case_id, env)


# ── 业务写（§6.1 PATCH 行） ────────────────────────────────────


def patch_case(user_id: str, case_id: str, patch: dict[str, Any]) -> dict[str, Any]:
    """案件信息/资料/证据/争点/关系的业务写：按字段整体替换（不做 JSON Patch）。

    `name` 是权威（§5.4）：核心工作区显示名的 G1 PATCH 同步由前端 best-effort
    调 `/api/workspaces/{id}`（F-4）——域 import `prismclaw.app.web` 被 c3 合同
    禁止，后端无法直调核心路由。

    `searches` 变更时同一次写锁内联动追加 `kind=search` runRecord（§4.4 追加
    时点：检索记录与审计轨迹原子同源）——只追加新增 id 的条目，重复 PATCH
    同内容不再追加。
    """
    with workbench_write_lock(_ws_dir(user_id, case_id)):
        env = _load_envelope(user_id, case_id)
        if env is None:
            raise CaseNotFound("案件不存在")
        _require_legal(env)
        _assert_writable(env)
        fields = validate_patch(patch, env.data)
        old_search_ids = {s.id for s in env.data.searches} if "searches" in fields else set()
        for key, value in fields.items():
            if key == "name":
                env.name = value
            else:
                setattr(env.data, key, value)
                # 整体替换含降级条目：该字段旧的 corrupt 桶条目随替换一并清掉
                env.data.corruptEntries.pop(key, None)
        if "searches" in fields:
            now = _now()
            for search in env.data.searches:
                if search.id in old_search_ids:
                    continue
                env.data.runRecords.append(
                    RunRecord(
                        id=_next_run_record_id(env),
                        kind="search",
                        payload={
                            "searchId": search.id,
                            "query": search.query,
                            "scope": search.scope,
                            "dataAsOf": search.dataAsOf,
                            "receipt": search.receipt,
                        },
                        createdAt=now,
                    )
                )
        _save_envelope(user_id, case_id, env)
    return _detail_payload(user_id, case_id, env)


# ── 导入对账（§5.1 恢复四步、§6.1 reconcile 行） ────────────────


def reconcile_case(user_id: str, case_id: str, payload: ReconcileInput) -> dict[str, Any]:
    """扫实际文件树 vs 已登记 `materials[].path`，差集补登记（新 M 编号）。

    - 已登记路径跳过；`a (1).pdf` 同名冲突产物按新 path 如实各登记一条，
      **不自动合并**（C5：由律师标 duplicate）；
    - 无信封 → 创建信封（提交标记）。请求体没有 name 字段（§6.1），信封 name
      暂用 caseId，前端续传完成后改名——设计未定义此场景的 name 来源。
    """
    with workbench_write_lock(_ws_dir(user_id, case_id)):
        env = _load_envelope(user_id, case_id)
        if env is not None:
            _require_legal(env)
            _assert_writable(env)
        ws = _ws_dir(user_id, case_id)
        if not ws.is_dir():
            raise CaseNotFound("案件工作区不存在")
        actual = _scan_material_files(ws)
        created = env is None
        now = _now()
        if env is None:
            env = CaseEnvelope(
                schemaVersion=ENVELOPE_SCHEMA_VERSION,
                id=case_id,
                domain="legal",
                name=case_id,
                status="active",
                owner=user_id,
                createdAt=now,
                updatedAt=now,
                archivedAt=None,
                data=CaseData(),
            )
        # 损坏条目的 path 也视为已登记：文件若仍在磁盘，对账不得为同一 path 再发 M 号。
        registered = {m.path for m in env.data.materials}
        for entries in env.data.corruptEntries.values():
            registered.update(e["path"] for e in entries if isinstance(e.get("path"), str))
        new_paths = [rel for rel in actual if rel not in registered]
        for rel in new_paths:
            env.data.materials.append(
                Material(
                    id=next_sequence_id([m.id for m in env.data.materials], "M", 3),
                    path=rel,
                    folder=_folder_of(rel),
                    source="导入",
                    receivedAt=now,
                    note="",
                )
            )
        if created or new_paths:
            actual_set = set(actual)
            unreconciled = [u.path for u in payload.uploaded if u.path not in actual_set]
            env.data.runRecords.append(
                RunRecord(
                    id=_next_run_record_id(env),
                    kind="import",
                    payload={
                        "uploaded": [u.model_dump() for u in payload.uploaded],
                        "skipped": [s.model_dump() for s in payload.skipped],
                        "registered": len(new_paths),
                        "unreconciled": unreconciled,
                    },
                    createdAt=now,
                )
            )
            _save_envelope(user_id, case_id, env)
    return {
        "registered": len(new_paths),
        "skipped": len(set(actual) & registered),
        "materials": [m.model_dump() for m in env.data.materials],
    }


# ── 归档 / 恢复（§5.5、§6.1 archive 行） ────────────────────────


def archive_case(user_id: str, case_id: str, action: str) -> dict[str, Any]:
    """归档/恢复：信封 status/archivedAt + runRecords(kind=archive)。"""
    with workbench_write_lock(_ws_dir(user_id, case_id)):
        env = _load_envelope(user_id, case_id)
        if env is None:
            raise CaseNotFound("案件不存在")
        _require_legal(env)
        _assert_schema_current(env)
        now = _now()
        if action == "archive":
            if env.status == "archived":
                raise CaseConflictError("案件已归档")
            env.status = "archived"
            env.archivedAt = now
        else:  # restore
            if env.status == "active":
                raise CaseConflictError("案件未归档，无需恢复")
            env.status = "active"
            env.archivedAt = None
        env.data.runRecords.append(
            RunRecord(
                id=_next_run_record_id(env),
                kind="archive",
                payload={"action": action},
                createdAt=now,
            )
        )
        _save_envelope(user_id, case_id, env)
    return _detail_payload(user_id, case_id, env)


# ── handoff 记录（D1：R 编号先于 submitHandoff 分配） ────────────


def record_handoff(user_id: str, case_id: str, task: str, title: str) -> str:
    """① submitHandoff **之前**分配 R 编号并落 pending handoff 记录（§5.3/D1）。

    runRecordId 必须先于任务文本存在，运行记录与后续会话才能共用同一 R 编号。
    sessionId 此时未知 → null，onComplete 时由
    `complete_handoff` 补全——runRecords 唯一允许的补全。
    对应端点 `POST /api/legal/case/{caseId}/handoff`（§6.1）。
    """
    if task not in HANDOFF_TASKS:
        raise CaseValidationError(f"未知 handoff task：{task}")
    with workbench_write_lock(_ws_dir(user_id, case_id)):
        env = _load_envelope(user_id, case_id)
        if env is None:
            raise CaseNotFound("案件不存在")
        _require_legal(env)
        _assert_writable(env)
        rid = _next_run_record_id(env)
        env.data.runRecords.append(
            RunRecord(
                id=rid,
                kind="handoff",
                payload={
                    "runRecordId": rid,
                    "sessionId": None,
                    "status": "pending",
                    "task": task,
                    "title": title,
                },
                createdAt=_now(),
            )
        )
        _save_envelope(user_id, case_id, env)
    return rid


def complete_handoff(
    user_id: str,
    case_id: str,
    run_record_id: str,
    session_id: str | None,
    status: str,
    reason: str | None = None,
) -> dict[str, Any]:
    """③ onComplete 补全 handoff 记录：**只补一次**，只写 sessionId/status/reason 三键。

    （D1、§6.1 complete 行）

    - 已是终态（committed/failed/cancelled）再调 → CaseConflictError（409），
      不改写已终态记录；
    - pending 才允许补全；`reason` 可省，不传不写；
    - accepted=false / failed / cancelled 都走这里（status 区分），不作回写触发。
    """
    run_record_id = validate_run_record_id(run_record_id)
    if status not in HANDOFF_STATUSES:
        raise CaseValidationError(f"非法 handoff status：{status}")
    with workbench_write_lock(_ws_dir(user_id, case_id)):
        env = _load_envelope(user_id, case_id)
        if env is None:
            raise CaseNotFound("案件不存在")
        _require_legal(env)
        _assert_writable(env)
        record = next(
            (
                rec
                for rec in env.data.runRecords
                if rec.kind == "handoff" and rec.id == run_record_id
            ),
            None,
        )
        if record is None:
            raise CaseNotFound(f"handoff 记录不存在：{run_record_id}")
        if record.payload.get("status") in HANDOFF_STATUSES:
            raise CaseConflictError(f"handoff 记录已是终态，只补一次：{run_record_id}")
        record.payload["sessionId"] = session_id
        record.payload["status"] = status
        if reason is not None:
            record.payload["reason"] = reason
        _save_envelope(user_id, case_id, env)
    return _detail_payload(user_id, case_id, env)
