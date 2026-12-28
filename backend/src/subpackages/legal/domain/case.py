"""法律案件看板 — 领域对象与纯规则（无 IO、无框架依赖）。

分层规矩见 `docs/architecture/biz_domain/domain-package-template.md` §4.1：
本模块只放数据结构与纯判断，不 import FastAPI / 文件系统 / 核心 app 层。
数据 schema 以 `.trae/designs/legal-case-handling-design.md` §4.1 为唯一契约。

## 案件 id 校验与核心边界（C4 / 工作台存储统一 P3）

c3 合同禁止业务域 import `prismclaw.app.*`（零豁免：鉴权由核心挂载域路由时
统一验签，`user_id` 经 `request.state` 下发）；域允许依赖 `prismclaw.schema`
与 `prismclaw.infra`。案件 id 的**业务形状**（`case-<8hex>`）由本模块正则自持，
它是核心工作区 id 合法字符集的严格子集，保留名 / 点前缀在该正则下本就不可达；
文件系统边界（目录解析、扫描跳过保留目录）统一由 `prismclaw.infra.workspace_ids`
与 `iter_workspace_dirs` / `resolve_workspace_dir` 把守，域内不再镜像保留名集合。
**禁止 import `prismclaw.app.web.*`** —— 违反会被 lint-imports 的
c3-domain-no-core-upper 合同直接判红。

## 两个 schemaVersion 不是一回事（设计 §4.6）

- 信封外层 `schemaVersion`：核心信封契约版本，默认值引用核心
  `ENVELOPE_SCHEMA_VERSION`，迁移归核心（`migrate_envelope` 注册表）；
- `data.schemaVersion`（本模块 `CURRENT_SCHEMA_VERSION`）：legal 域私有载荷
  版本，演进与拒写由 legal 自己负责。二者当前同为 1 但不得互相绑定。
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from prismclaw.schema.content.workbench import ENVELOPE_SCHEMA_VERSION

# ── 信封与 data 版本 ──────────────────────────────────────────────

#: legal 域 `data.schemaVersion` 当前版本（设计 §4.1 / §4.6：归域维护，
#: 不与核心信封 ENVELOPE_SCHEMA_VERSION 绑定）。读到未知更高版本 → 只读 +
#: “请升级”（服务层执行）。
CURRENT_SCHEMA_VERSION = 1

# ── 案件 id / 案件名规则 ────────────────────────────────────────

#: 案件 id：域内生成 `case-` + 8 位小写 hex（§3.4，不依赖核心生成规则）。
CASE_ID_RE = re.compile(r"^case-[0-9a-f]{8}$")

#: 案件名 = 工作区显示名，与核心 `_clean_workspace_name` 同一正则（设计 C1）：
#: 原型里的 `·（）` 等字符会让核心 PATCH 400，两侧必须单源同规则。
#: 正则串与核心 `workspace.py::_WORKSPACE_NAME_ALLOWED_RE` 逐字一致。
CASE_NAME_RE = re.compile(
    "^[\\u4e00-\\u9fa5a-zA-Z0-9 \\u3000_-]+$"
)  # == 核心 _WORKSPACE_NAME_ALLOWED_RE

CASE_NAME_MAX = 64

#: R 编号格式。
RUN_RECORD_ID_RE = re.compile(r"^R\d+$")

#: handoff 记录的 task 取值（§4.4 / §6.1 handoff 行；assistant = 案件 AI 助手）。
HANDOFF_TASKS = ("ai_organize", "evidence_list", "cross_exam", "report", "assistant")

#: handoff 终态（§4.4，onComplete 补全用）。
HANDOFF_STATUSES = ("committed", "failed", "cancelled")


class CaseValidationError(ValueError):
    """域内校验失败（案件 id / 案件名 / patch 结构）。

    api 层捕获后转 400——业务规则错误不该是 500。
    """


# ── 校验规则（纯函数） ──────────────────────────────────────────


def validate_case_id(raw: str) -> str:
    """案件 id 业务形状校验：必须是 `case-<8位小写hex>`。

    该正则是核心工作区 id 规则（`clean_workspace_id` 允许中文/字母/数字/`_-`、
    拒保留名/点前缀/超长）的严格子集，因此保留名（`default`/`sessions`/…）、
    点前缀、大写与非 hex 在这里一律被拒，无需再镜像核心保留名集合。
    文件系统扫描时的目录级过滤由 `iter_workspace_dirs` 统一负责。
    违规抛 :class:`CaseValidationError`（api 层转 400）。
    """
    if not CASE_ID_RE.fullmatch(raw):
        raise CaseValidationError(f"非法案件 id：{raw!r}")
    return raw


def validate_case_name(raw: str) -> str:
    """案件名校验：strip + 非空 + ≤64 + 核心同正则（设计 C1）。

    两侧共用同一规则是硬要求：信封 `name` 是权威，但改名还要 best-effort 同步
    核心工作区显示名，名字不合规会让核心 PATCH 400。
    """
    if not isinstance(raw, str):
        raise CaseValidationError("案件名须为字符串")
    name = raw.strip()
    if not name:
        raise CaseValidationError("案件名不能为空")
    if len(name) > CASE_NAME_MAX:
        raise CaseValidationError(f"案件名过长（最多 {CASE_NAME_MAX} 字符）")
    if not CASE_NAME_RE.fullmatch(name):
        raise CaseValidationError("案件名含非法字符（可用：中文/字母/数字/空格/_/-）")
    return name


def validate_run_record_id(raw: str) -> str:
    """R 编号格式校验（`R1`、`R23`…；§4.4）。"""
    if not RUN_RECORD_ID_RE.fullmatch(raw):
        raise CaseValidationError(f"非法 runRecordId：{raw!r}")
    return raw


def validate_dir_path(raw: str) -> str:
    """目录相对路径校验（相对 `materials/`，v9.3 目录树 mkdir/move 用）。

    规则：strip 后非空；逐段拒空段 / `.` / `..` / 反斜杠（防 Windows 分隔符
    绕过）；去首尾斜杠归一为相对路径。**不做**字符集白名单——中文目录名是
    主场景，逐段安全检查 + 服务层 containment resolve 兜底即可。
    """
    if not isinstance(raw, str):
        raise CaseValidationError("目录路径须为字符串")
    path = raw.strip().strip("/")
    if not path:
        raise CaseValidationError("目录路径不能为空")
    parts = path.split("/")
    for segment in parts:
        if not segment or segment in (".", "..") or "\\" in segment:
            raise CaseValidationError(f"非法目录路径：{raw!r}")
    if len(path) > 200:
        raise CaseValidationError("目录路径过长（最多 200 字符）")
    return "/".join(parts)


def validate_file_name(raw: str) -> str:
    """文件名校验（不含目录分隔符；v9.3 文件重命名用）。

    不拒点前缀——`.DS_Store` 等真实存在，只拒路径分隔与 `.`/`..` 段。
    """
    if not isinstance(raw, str):
        raise CaseValidationError("文件名须为字符串")
    name = raw.strip()
    if not name:
        raise CaseValidationError("文件名不能为空")
    if "/" in name or "\\" in name or name in (".", ".."):
        raise CaseValidationError(f"非法文件名：{raw!r}")
    if len(name) > 200:
        raise CaseValidationError("文件名过长（最多 200 字符）")
    return name


def next_sequence_id(existing: Iterable[str], prefix: str, width: int = 0) -> str:
    """下一个单调递增编号：读现有最大值 + 1，删除不复用（§4.1 编号规则）。

    ``M%03d``（width=3）用于 M/E；``%d``（width=0）用于 I/D/S/R。
    只统计形如 ``<prefix><数字>`` 的 id，脏值忽略不炸。
    """
    top = 0
    for value in existing:
        matched = re.fullmatch(rf"{re.escape(prefix)}(\d+)", value)
        if matched:
            top = max(top, int(matched.group(1)))
    number = top + 1
    return f"{prefix}{number:0{width}d}" if width else f"{prefix}{number}"


# ── 领域对象（§4.1 data schema 一一对应） ────────────────────────


class Party(BaseModel):
    name: str
    role: str = ""


class TimelineEntry(BaseModel):
    date: str = ""
    event: str = ""
    #: 引用标注（如 `E001|对方主张 · 待核`）；tone=conflict 时冲突日期并列保留。
    ref: str = ""
    tone: Literal["normal", "conflict"] = "normal"


class Deadline(BaseModel):
    """期限（D 编号，非文书）。"""

    id: str
    due: str = ""
    title: str = ""
    status: str = "待办"


class WorkLog(BaseModel):
    date: str = ""
    text: str = ""


class TodoItem(BaseModel):
    """手动待办（T 编号，v9.3 概述「案件待办」）：律师手工增删勾选，
    与 deadlines（程序期限）在 UI 合并为一张行动清单。"""

    id: str
    text: str = ""
    #: `YYYY-MM-DD`；空串 = 无期限（UI 显示「无期限」）。
    due: str = ""
    done: bool = False


class Material(BaseModel):
    """资料条目（M 编号）。文件事实 size/mtime 读取时扫目录，不落本结构（§4.2）。"""

    id: str
    #: API 口径的 `materials/...` 相对路径（拼 AI 任务文本时才转 `project/`，§4.5）。
    path: str
    folder: str = ""
    source: str = "导入"
    receivedAt: str = ""
    note: str = ""
    status: Literal["pending", "organized", "duplicate"] = "pending"
    duplicateOf: str | None = None
    importance: Literal["key", "normal", "ignore"] | None = None
    category: str | None = None
    stance: Literal["ours", "theirs"] | None = None
    submitStage: str | None = None


class EvidencePoint(BaseModel):
    """证据要点（E 编号）；选入证据目录 = 创建本对象。"""

    id: str
    #: 可为 null——未挂材料的要点单列提示补挂。
    materialId: str | None = None
    sourcePage: int | None = None
    kind: Literal["FACT", "CLAIM", "ANALYSIS", "ISSUE", "TODO_VERIFY"]
    title: str = ""
    content: str = ""
    provePurpose: str = ""
    fact: str = ""
    verifyStatus: Literal["待核", "已核"] = "待核"


class Issue(BaseModel):
    """争点（I 编号）。与证据要点的关系另存 IssueLink 关系行。"""

    id: str
    title: str = ""
    claimantView: str = ""
    opponentView: str = ""
    status: Literal["待梳理", "已梳理", "缺口待补"] = "待梳理"


class IssueLink(BaseModel):
    """争点↔证据关系（证据矩阵唯一数据源）；缺口不落行，由派生得到（§4.1）。"""

    issueId: str
    evidenceId: str
    relation: Literal["proves", "supports", "refutes"]


class SearchRecord(BaseModel):
    """检索记录（records 区；类案检索只记录范围与数据时点，不接 RAG）。"""

    id: str
    query: str = ""
    scope: str = ""
    dataAsOf: str = ""
    receipt: str = ""
    createdAt: str = ""


class RunRecord(BaseModel):
    """运行记录（只追加）；唯一例外是 handoff 记录在 onComplete 补全一次。"""

    id: str
    kind: Literal["import", "ai_organize", "handoff", "confirm", "search", "archive"]
    payload: dict[str, Any] = Field(default_factory=dict)
    createdAt: str = ""


class CaseData(BaseModel):
    """legal 私有 data 载荷（§4.1）。

    extra="allow"：读到未知更高 data.schemaVersion 时保留未知字段（只读展示 +
    请升级，服务层按 schemaVersion 拒写），避免读改写把未来字段静默剥掉。
    """

    model_config = ConfigDict(extra="allow")

    schemaVersion: int = CURRENT_SCHEMA_VERSION
    cause: str = ""
    caseNo: str = ""  # 可空；不伪造
    court: str = ""
    partyRole: str = ""
    client: str = ""
    parties: list[Party] = Field(default_factory=list)
    stage: str = ""
    stageStatus: Literal["active", "pending_material"] = "active"
    claimAmount: str = ""
    # v9.3 概述 15 字段补齐（原 8 项之外的 6 项，设计 §5.3 契约提案转实施）。
    # 除 caseType 外均为可空自由字符串，不伪造（执行案号/结案日期尤其）。
    executionCaseNo: str = ""
    # caseType 在 §5.6 语义收窄为案件类别：前端以 12 类 +「通用」select 枚举录入；
    # 后端保持自由字符串以兼容历史自由值/未来类别，映射缺失时前端回落通用专家。
    caseType: str = ""
    filingDate: str = ""
    expectedCloseDate: str = ""
    remark: str = ""
    judge: str = ""
    timeline: list[TimelineEntry] = Field(default_factory=list)
    deadlines: list[Deadline] = Field(default_factory=list)
    workLogs: list[WorkLog] = Field(default_factory=list)
    todos: list[TodoItem] = Field(default_factory=list)
    materials: list[Material] = Field(default_factory=list)
    evidencePoints: list[EvidencePoint] = Field(default_factory=list)
    issues: list[Issue] = Field(default_factory=list)
    issueLinks: list[IssueLink] = Field(default_factory=list)
    searches: list[SearchRecord] = Field(default_factory=list)
    runRecords: list[RunRecord] = Field(default_factory=list)
    #: 单条目损坏降级桶（§4.1 容错："单条目损坏整案不崩"）：读信封时数组条目
    #: model_validate 失败 → 原始 raw 移入本桶（key = 数组字段名），其余条目与
    #: 案件照常返回；详情响应时经 `merge_corrupt_entries` 合并回数组并打
    #: `corrupt: true` 标记。随信持久化，读改写不丢数据。不在 patch 白名单。
    corruptEntries: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)


class CaseEnvelope(BaseModel):
    """`workbench-data.json` 通用信封（domain-package-template §4.7）+ legal data。

    与核心 `WorkbenchEnvelope` 保持组合复用而非继承：外层字段逐字同构（由服务层
    先过核心 `validate_envelope`），`data` 则是强类型 `CaseData`。
    """

    model_config = ConfigDict(extra="allow")

    schemaVersion: int = ENVELOPE_SCHEMA_VERSION
    id: str
    domain: str
    name: str
    status: Literal["active", "archived"] = "active"
    owner: str = ""
    createdAt: str = ""
    updatedAt: str = ""
    archivedAt: str | None = None
    data: CaseData


# ── 请求输入（§6.1 请求体；服务层消费，故住 domain 而非 api） ──


class MaterialInput(BaseModel):
    """POST `materials[]` 输入：只带登记所需字段，M 编号与业务状态由服务分配。"""

    path: str
    folder: str = ""
    source: str = "导入"
    receivedAt: str = ""
    note: str = ""


class CreateCaseInput(BaseModel):
    """POST /api/legal/case 请求体（§6.1 逐字）：导入第 ③ 步 / 新建空案件。"""

    id: str
    name: str
    cause: str = ""
    #: 案件类别（§5.6：新建时选择，类别→专家映射的依据）；自由串，未选/遗留值回落通用。
    caseType: str = ""
    caseNo: str = ""
    court: str = ""
    partyRole: str = ""
    client: str = ""
    parties: list[Party] = Field(default_factory=list)
    stage: str = ""
    claimAmount: str = ""
    materials: list[MaterialInput] = Field(default_factory=list)


class UploadedFile(BaseModel):
    path: str
    originalName: str


class SkippedFile(BaseModel):
    name: str
    code: str


class ReconcileInput(BaseModel):
    """POST /api/legal/case/{caseId}/reconcile 请求体（§6.1，本次上传结果可空）。"""

    uploaded: list[UploadedFile] = Field(default_factory=list)
    skipped: list[SkippedFile] = Field(default_factory=list)


# ── PATCH 字段白名单（§6.1：按字段整体替换，不做 JSON Patch） ────

PATCH_SCALAR_FIELDS: tuple[str, ...] = (
    "cause",
    "caseNo",
    "court",
    "partyRole",
    "client",
    "stage",
    "claimAmount",
    "executionCaseNo",
    "caseType",
    "filingDate",
    "expectedCloseDate",
    "remark",
    "judge",
)

PATCH_ARRAY_FIELDS: dict[str, type[BaseModel]] = {
    "parties": Party,
    "timeline": TimelineEntry,
    "deadlines": Deadline,
    "workLogs": WorkLog,
    "todos": TodoItem,
    "materials": Material,
    "evidencePoints": EvidencePoint,
    "issues": Issue,
    "issueLinks": IssueLink,
    "searches": SearchRecord,
}

#: `stageStatus` 枚举（§4.1：active / pending_material）。CaseData 无
#: validate_assignment，setattr 不拦枚举——必须在 validate_patch 显式校验。
STAGE_STATUSES: tuple[str, ...] = ("active", "pending_material")

#: 数组条目 id 格式（§4.1 编号规则，与 `next_sequence_id` 产出一致）：
#: M/E 至少三位（`M%03d`，≥1000 条时 `M1000` 不定宽，故用 `\d{3,}` 不封顶），
#: I/D/S 顺序递增不定宽。只对带 id 的数组生效。
ARRAY_ID_PATTERNS: dict[str, re.Pattern[str]] = {
    "materials": re.compile(r"^M\d{3,}$"),
    "evidencePoints": re.compile(r"^E\d{3,}$"),
    "issues": re.compile(r"^I\d+$"),
    "deadlines": re.compile(r"^D\d+$"),
    "searches": re.compile(r"^S\d+$"),
    "todos": re.compile(r"^T\d+$"),
}

#: CaseData 全部"模型条目数组"字段 → 条目模型（读路径逐条降级校验用）。
DATA_ARRAY_MODELS: dict[str, type[BaseModel]] = {**PATCH_ARRAY_FIELDS, "runRecords": RunRecord}


def validate_patch(patch: dict[str, Any], existing: CaseData | None = None) -> dict[str, Any]:
    """校验 PATCH `patch` 字典：未知字段 / 类型错误 / 数组条目 schema 不符 → 400。

    返回规范化结果（name 已过 `validate_case_name`，数组条目已 model_validate）。
    数组按**整体替换**（§6.1），不做过滤合并——合并语义会让"删除一条"永远删不掉。

    ``existing`` 为当前信封 data（服务层写锁内传入），用于引用存在性校验：
    ``issueLinks`` 的 issueId/evidenceId、``materials[].duplicateOf`` 必须存在于
    同 patch 或现有信封；不传时只按 patch 自身闭合校验（纯函数测试用）。
    """
    if not patch:
        raise CaseValidationError("patch 为空")
    out: dict[str, Any] = {}
    for key, value in patch.items():
        if key == "name":
            out["name"] = validate_case_name(value)
        elif key == "stageStatus":
            if value not in STAGE_STATUSES:
                raise CaseValidationError("stageStatus 须为 active 或 pending_material")
            out[key] = value
        elif key in PATCH_SCALAR_FIELDS:
            if not isinstance(value, str):
                raise CaseValidationError(f"patch 字段 {key} 须为字符串")
            out[key] = value
        elif key in PATCH_ARRAY_FIELDS:
            if not isinstance(value, list):
                raise CaseValidationError(f"patch 字段 {key} 须为数组")
            model = PATCH_ARRAY_FIELDS[key]
            items: list[BaseModel] = []
            for raw in value:
                try:
                    items.append(model.model_validate(raw))
                except ValidationError as exc:
                    raise CaseValidationError(
                        f"patch 字段 {key} 条目非法：{validation_summary(exc)}"
                    ) from exc
            out[key] = items
        else:
            raise CaseValidationError(f"未知 patch 字段：{key}")
    _validate_patch_ids_and_refs(out, existing)
    return out


def _patch_id_set(out: dict[str, Any], field: str, existing: CaseData | None) -> set[str]:
    """patch 该数组的 id 集 ∪ 现有信封该数组的 id 集（引用校验的已知域）。"""
    known: set[str] = set()
    items = out.get(field)
    if isinstance(items, list):
        known.update(item.id for item in items)
    if existing is not None:
        known.update(item.id for item in getattr(existing, field))
    return known


def _validate_patch_ids_and_refs(out: dict[str, Any], existing: CaseData | None) -> None:
    """数组条目 id 格式 + 数组内唯一 + 引用存在性（复核建议 5，§6.1 PATCH 行）。"""
    for field, pattern in ARRAY_ID_PATTERNS.items():
        items = out.get(field)
        if not isinstance(items, list):
            continue
        seen: set[str] = set()
        for item in items:
            if not pattern.fullmatch(item.id):
                raise CaseValidationError(f"patch 字段 {field} 条目 id 格式非法：{item.id!r}")
            if item.id in seen:
                raise CaseValidationError(f"patch 字段 {field} id 重复：{item.id}")
            seen.add(item.id)

    links = out.get("issueLinks")
    if isinstance(links, list):
        known_issues = _patch_id_set(out, "issues", existing)
        known_evidence = _patch_id_set(out, "evidencePoints", existing)
        for link in links:
            if link.issueId not in known_issues:
                raise CaseValidationError(f"issueLinks 引用的争点不存在：{link.issueId}")
            if link.evidenceId not in known_evidence:
                raise CaseValidationError(f"issueLinks 引用的证据要点不存在：{link.evidenceId}")

    materials = out.get("materials")
    if isinstance(materials, list):
        known_materials = _patch_id_set(out, "materials", existing)
        for material in materials:
            # path 与 POST 同口径校验（对称）：只认 materials/ 前缀、拒 .. 段——
            # 读侧虽有 is_relative_to 兜底，写入任意字符串会让引用渲染层长期带毒。
            if not material.path.startswith("materials/") or ".." in material.path.split("/"):
                raise CaseValidationError(f"materials path 非法：{material.path!r}")
            if material.duplicateOf is not None and material.duplicateOf not in known_materials:
                raise CaseValidationError(f"materials 引用的原始资料不存在：{material.duplicateOf}")


# ── 派生数据 ────────────────────────────────────────────────────


def case_counts(data: CaseData) -> dict[str, int]:
    """看板/详情 counts 派生（§6.1 CaseSummary.counts）。"""
    return {
        "materials": len(data.materials),
        "evidence": len(data.evidencePoints),
        "issues": len(data.issues),
    }


def validation_summary(exc: ValidationError) -> str:
    """pydantic ValidationError 的短摘要（错误摘要要进 runRecords，不能整段刷屏）。"""
    parts = [
        f"{'.'.join(str(loc) for loc in err['loc'])}: {err['msg']}" for err in exc.errors()[:3]
    ]
    return f"{len(exc.errors())} 处校验错误（" + "；".join(parts) + "）"


# ── 单条目损坏降级（§4.1 容错："单条目损坏整案不崩"） ────────────


def degrade_corrupt_entries(
    data_raw: dict[str, Any],
) -> tuple[dict[str, Any], dict[str, list[dict[str, Any]]]]:
    """读校验三阶段中的第 2 阶段（服务层 `_parse_envelope` 调用，纯函数）。

    第 1 阶段是核心 `validate_envelope`（外层信封契约），第 3 阶段是
    `CaseEnvelope.model_validate`（legal 强类型）。信封外层
    （schemaVersion/id/domain/status/data 骨架）损坏不在此处理——
    交给核心校验 / `CaseEnvelope.model_validate` 整案判损坏（列表跳过 / 详情 404）。
    本函数只管 ``data`` 内的模型条目数组：逐条 ``model_validate``，失败条目
    降级进返回的桶（key = 数组字段名，raw 原样保留、非 dict 条目规整为
    ``{"raw": ...}``），其余条目原样留在清洗后的 dict 里。
    """
    clean = dict(data_raw)
    corrupt: dict[str, list[dict[str, Any]]] = {}
    for field, model in DATA_ARRAY_MODELS.items():
        entries = clean.get(field)
        if not isinstance(entries, list):
            continue  # 非列表是字段级整案损坏，不是"单条目"，交整案校验判 404
        good: list[Any] = []
        bad: list[dict[str, Any]] = []
        for entry in entries:
            try:
                model.model_validate(entry)
            except ValidationError:
                bad.append(entry if isinstance(entry, dict) else {"raw": entry})
            else:
                good.append(entry)
        if bad:
            clean[field] = good
            corrupt[field] = bad
    return clean, corrupt


def merge_corrupt_entries(data_dump: dict[str, Any]) -> None:
    """详情响应前把降级条目合并回对应数组并打 ``corrupt: true`` 标记（原地改）。

    输入是 `CaseData.model_dump()` 结果——降级桶只在读响应时浮出，数组里
    永远只有通过校验的条目，服务层各写路径无需感知损坏条目。
    """
    for field, entries in data_dump.pop("corruptEntries", {}).items():
        data_dump[field].extend({**entry, "corrupt": True} for entry in entries)
