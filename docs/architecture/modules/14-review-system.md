# 14 — 审查系统 (Review System)

## 职责概述

审查系统（Review System）是 PrismClaw 的文件变更审查基础设施，为 AI 代理产生的所有文件编辑提供基线快照、变更追踪、用户确认/驳回和原子回滚能力。核心职责包括：

- **基线快照**：首次编辑时自动捕获文件原始内容（content-addressable blob）
- **变更追踪**：以 append-only 事件流记录所有编辑、决策和物化操作
- **文件格式策略**：统一审查合约 `ReviewableChange`，按格式分派不同策略（text/code / xlsx / pptx / docx）
- **原子回滚**：通过 `materializer` 的 temp+fsync+os.replace 保证文件写入原子性
- **一致性校验**：reconcile 机制检测 out-of-band 修改，防止盲目覆盖
- **Blob GC**：基于引用计数的垃圾回收，安全删除未被任何 ledger 引用的旧 blob

## 架构总览

**[查看交互式架构图](../diagrams/14-review-system.html)**

```
┌──────────────────────────────────────────────────────────────────────────┐
│                          审查系统模块总览                                 │
│                                                                          │
│  ┌─────────────────────────────────────────────────────────────────┐    │
│  │                     dispatch(fmt) → 策略派发                    │    │
│  │  ┌──────────────┐  ┌──────────────────┐  ┌──────────────┐      │    │
│  │  │  TextChange  │  │ SpreadsheetChange│  │  DocxChange  │      │    │
│  │  │ (text/code)  │  │   (xlsx/pptx)    │  │    (docx)    │      │    │
│  │  └──────┬───────┘  └────────┬─────────┘  └──────┬───────┘      │    │
│  └─────────┼───────────────────┼───────────────────┼───────────────┘    │
│            │                   │                   │                    │
│            ▼                   ▼                   ▼                    │
│  ┌─────────────────┐  ┌───────────────┐  ┌────────────────────┐        │
│  │ ReviewRegistry  │  │office_engines │  │ build_artifact     │        │
│  │ reject/confirm  │  │revert_office  │  │ save_reviewed      │        │
│  └────────┬────────┘  │    _ops       │  └────────┬───────────┘        │
│           │           └───────────────┘           │                    │
│           ▼                                       ▼                    │
│  ┌─────────────────┐                  ┌────────────────────┐           │
│  │   ReviewSet     │                  │ ChangeTrackingStore│           │
│  │  (纯状态容器)   │                  │   (Office 追踪)    │           │
│  └────────┬────────┘                  └────────────────────┘           │
│           ▼                                                             │
│  ┌─────────────────┐                                                   │
│  │  ReviewEvent    │── append-only → review_events.jsonl               │
│  └────────┬────────┘                                                   │
│           ▼                                                             │
│  ┌──────────────────────────┐     ┌──────────────────┐                 │
│  │FileSystemContentStore    │     │   materializer   │                 │
│  │ blobs/<sha256>           │     │ 原子写入:        │                 │
│  │ put → ContentRef         │────→│ temp→fsync→      │                 │
│  │ get → SHA-256 校验       │     │   os.replace     │                 │
│  └──────────────────────────┘     └──────────────────┘                 │
│           ▲                                                             │
│  ┌────────┴────────┐                                                   │
│  │ reconcile       │── MATCH / DRIFTED / MISSING                       │
│  └─────────────────┘                                                   │
│  ┌─────────────────┐                                                   │
│  │ lifecycle (GC)  │── 引用计数 + 保留窗口 → GcReport                  │
│  └─────────────────┘                                                   │
└──────────────────────────────────────────────────────────────────────────┘
```

**关键设计原则**：
- 事件溯源 + 策略模式：`ReviewSet` 是纯状态容器，不执行 IO；`ReviewRegistry` 负责持久化和物化
- 事件流 append-only（`review_events.jsonl`），永不原地修改
- `ContentStore` 每次 `get` 都重新校验 SHA-256，杜绝静默损坏
- docx 审查**不修改**原文件，而是生成带 tracked-changes 的审查产物
- 策略按格式分派：text/code → `TextChange`，xlsx/pptx → `SpreadsheetChange`，docx → `DocxChange`

## 文档审阅提交与交付契约（`toolkit/document_review/` + `toolkit/office/review_delivery.py`）

### profile、findings 与归档

`submit_document_review` 是唯一文档审阅提交入口，只接受本轮附件清单中的 `source_ref`，不接受 `source_name`、裸文件名或 inbox 回退，并复核任务级附件 SHA。核心公共字段为 `id`、`anchor.quote`、`issue`、`action`、`verified`；`severity`、`clause`、`basis` 等业务字段由当前技能目录的 `review_profile.json` 声明。profile 同时提供业务提示、报告字段与免责声明、PDF 批注标签/颜色/上下文以及报告文件名后缀，不加载专家 Python 插件。

`document_review/contract.py` 负责公共 action/anchor 规则、完整业务 JSON Schema 合并、错误聚合和 canonical 派生；模型投影与执行期共用同一 Schema，profile 中的 `allOf/if/then` 等组合约束不会被丢弃，`$ref` 因自包含要求被拒绝。`replace`/`insert` 的 `recommended_text`、`insert` 的 `original_text`、`comment` 的 `comment` 按 action 必填；`verified:false` 必须提供 `verification_note`。非法 findings 在创建 job 前整批返回字段路径与修复提示。新归档使用 `schema_version="document-review-v1"`，source、SHA、engine qid、profile 版本/指纹、review 归档参数和统计由核心写入 findings 与 apply report；其中 `review.stance/strictness/document_type` 只随原始 findings 留档，不改变校验或渲染规则，`review.reviewer` 同时作为 Office/PDF 作者名。回执校验 apply report 中的 qid、profile 版本与指纹。历史 v2 归档只读，不参与新提交校验。

### 单绑定、动态 Schema 与恢复

技能存在 `review_profile.json`、`allowed_tools` 显式包含 `submit_document_review` 且 `execution_mode=inline` 时才形成审阅绑定；fork/subagent 模式与 root-only 提交不相容，会在激活期被拒绝。`DeliveryContract.name` 是 qualified skill id，`profile_json` 保存规范化后的完整 profile 快照，指纹由其内容派生；激活与持久化反序列化共用完整校验，包括安全后缀、核心字段不可覆盖、自包含 Schema 和 `jsonschema.check_schema`，因此损坏的 TaskSpec/快照不会被当作可渲染契约。身份解析与 `SkillRuntime` 使用同一 owner 回退：目录条目缺少 `expert_name` 时从专家 manifest 的 `loaded_from` 补齐，提交授权也按该 canonical qid 核对，不能借同名裸技能跨包放行。一个 task 至多一个 `review_contract`：同批激活多个审阅技能、改绑另一 qid，或本轮重新激活同一 qid 但磁盘 profile 已变化，都显式失败。启动批处理中正文加载/策略构建失败的技能不建立新绑定，已有持久契约保持不变。TaskSpec 与 completion checkpoint 持久化同一快照；恢复只把持久契约作为权威，既有 active 身份不重读专家目录，也不因其他技能后来新增 profile 而失败。旧裸 `contract-review` resolver 与 `delivery_contracts` 字段转换均不存在。

每轮模型请求只对 `submit_document_review` 的函数 Schema 做深拷贝投影，不修改全局工具参数。模型看到的业务字段、执行期 `compile_findings` 和归档均来自当前持久 profile；完整工具 Schema（含动态 findings items）进入 `tool_schemas_fingerprint`。

### 权限、发布与完成证据

工具 `skill_gated=true`、`main_only`，不在 `_UNIVERSAL_TOOLS` 或 `_CORE_VISIBLE_TOOLS`。未由技能白名单解锁时不可见、不可调、不可搜索；执行期再次要求当前 root 会话和 canonical active qid，子代理、独立 child session 与团队成员不能提交。`EXPERT_MODE_TOOLS` 只是专家作用域上限，不替代技能白名单。

提交先在 `tool_results/<job_id>/` 生成 canonical findings、apply report 和回执，再以同文件系统硬链接 no-replace 发布到 `outbox/<job_id>/`；落痕产物先发布，报告最后发布。生成失败只清理本 job 的暂存文件和空目录；一旦已有文件发布，后续异常返回 `published_without_receipt`，不允许模型重复覆盖。

审阅任务的基础完成准则同时要求报告 glob 存在和 `document-review-receipt-v1` 验收；成功提交再追加 exact report 的存在、非空和模板验收。完成内核把物理报告路径与当前 TaskSpec 传给 verifier；回执核对 job、workspace 相对报告路径、报告 SHA、当前 profile 指纹及任务附件 source path/SHA，并读取同 job 的 `apply_report.json`，先核对核心签发并随 EvidenceRecord 持久化的 `apply_report_sha256`，再检查 source/report SHA、items/计数守恒，以及 apply report 精确声明的 `artifact_name` 对应文件哈希；无 artifact 时不得残留 DOCX/PDF 冒充成功产物。事后修改 apply report 的任何状态、计数或 artifact 声明都会因原始字节哈希不符而失败；`apply_report_status/readback_status/source_status` 等自报状态不是完成证据，回执也不重复保存计数。证据台账将报告内容 SHA、实际写入路径和回执关联到同 task；恢复时允许复用该 task 的历史成功证据和写入路径，不依赖本轮 outbox 增量。`ensure_base_contract` 即使在 `contract_resolved` 后也会将 TaskSpec 的基础准则与恢复快照合并，保留已有 exact 证据；运行中动态绑定先持久化 TaskSpec，再对账完成状态。

contract-dispute-team 的 `handoff.findings` 使用独立的跨专业工作流模型（`issue_id/conclusion/recommendation/source_ids` 与 `blocker|info` 等），不是上述审阅 DTO，不做自动字段或等级映射。`memberDisabledTools` 禁用成员的 `submit_document_review`；团队 handoff 不自动转换为 root 文档审阅交付。

### PDF 定位与回读

PDF 定位分为候选搜索、字符/版式验证和几何生成三个阶段。reading-order/TextMap 路径保留规范化、重叠命中与跨行语义；该路径有候选时直接使用，无候选时使用 PDFium 原生 `TextPage.search()` 的字符区间；两者均无候选时，再按 PDFium 页内 raw 字符顺序执行 NFKC/空白归一搜索，并通过 `TextMap.source_span` 与 Python 偏移→raw 索引映射回完整 raw 字符；一个 raw 索引对应多个码点时按长度展开并去重，不能把字符串偏移直接当字符索引。raw-page 顺序只用于搜索，不等于合法阅读顺序，所有候选仍须通过几何验证。原生/归一候选必须通过同一 raw line 的间隙检查和相邻 raw line 的连续性检查。普通路径要求后续行左边界一致；对具备至少 3 条正文左边界行、2 条长行的单栏页，允许仅首行向右缩进、后续行回到同一正文左边界的条款。悬挂缩进、稀疏两行样本、跨栏、非相邻行和第二阅读路径不唯一时仍拒绝。候选存在但几何拒绝时保留 `hit_count` 与 `search_status=candidate_found`，`anchor_status=geometry_unavailable`，不再伪装成 `not_found`；这不代表可以安全高亮。`search_status/anchor_status/target_status/delivery_status` 记录阶段状态，DOCX/TXT 也补齐各自可确定的阶段；最终 `status` 保持既有报告契约。`located` 只表示目标已解析，不表示批注或修订已写入；builder 空产物、ReviewError、DOCX 桥未确认以及 PDF 回读缺少对应 `/NM + /Contents` 都会改为 `bridge_failed`，不计入 applied。PDF 全部未回读确认时不保留伪批注版，部分成功时只保留已确认项。报告包含 `highlighted/revisions_applied/skipped_by_stage`，其中 PDF 的 `highlighted` 是实际确认写入的高亮/批注数，不是 `action=comment` 数；`applied_inline/applied_comment` 按 finding 动作统计。`delivery_notice` 由格式能力、实际 artifact 和失败阶段确定性生成，工具结果与意见书共用，避免把“定位失败、没有批注版”误述为“PDF 不支持批注”。

内容流续接证据按当前 `/Tf` 字体的 ToUnicode 与操作数 `original_bytes` 解码，兼容 `TextStringObject`、`ByteStringObject` 和 `TJ` 数组；对象数量必须与显示操作一致，且逐对象文本核对通过后才允许相邻边。`Tm/Td/TD/T*`、非零 TJ 位移、XObject 等仍切断续接，少量无法解码的对象只断开自身相关边，不再使整页证据失效。该规则不表示任意逐片段 `Tm` 都是合法续接。

对“含冒号的引导行 + 统一缩进短选项”的列表，允许从引导行连接到一个或多个选项；quote 只覆盖单个选项时，由后续同缩进、行距稳定的未选中行补证。普通悬挂缩进、双栏和非相邻行不满足该条件。对行内大间隙，只有未旋转页面上直接内容流中的水平描边线段经 `cm` 变换后，以区间并集覆盖至少 80% 间隙、端点与基线位置合理时，才视为填空下划线；贯通整页的表格线不能作为跨栏理由。字符 tight box 异常扁平时（如下划线边界污染 CJK 字形），可回退同一 PDFium 字符的 loose box；整行高度取中位数并设下限，避免单个 loose 框放大行距与聚类容差。

该实现不声称解决任意 PDF 的全部阅读顺序问题。授权样本与合成回归只覆盖已验证的页面形态，不作为任意 PDF 的覆盖率承诺；下划线目前不覆盖 XObject、曲线或填充矩形，列表规则不是通用表格识别，任意多栏、跨表格单元、Form XObject 和竖排仍未证明安全。禁止通过放宽跨栏、悬挂缩进或无证据大间隙阈值提高召回，也不允许为单份合同添加页码、坐标或字符串特例。

### 定位状态与交付边界

定位状态按全文唯一命中决定：

- DOCX 统计可定位正文段落与表格单元格段落的全部重叠命中；页眉页脚/文本框等返回 `unsupported_story`，跨段 quote 返回 `unsupported_cross_paragraph`。
- PDF 与文本复用 `TextMap` 的 NFKC/空白/字素映射，按全部可提取文本页统计重叠命中。PDF 命中区间经归一化 source span 映射到阅读路径的 raw 字符索引，回读校验一致后生成 QuadPoints。PDF 定位以 raw line 为边界：行内异常间隙、未获内容流证明的不同文本对象或文本矩阵原点形成独立 run。只有同一 `BT` 内相邻 `Tj/TJ`、中间仅有 `Tf/TL`，且当前 `TJ` 数组无非零位移、显示操作与 PDFium 文本对象的数量和顺序一致、相连两个对象的 ToUnicode 解码文本均核对通过时，才作为字体续接允许跨越对象变化；`Tm/Td/TD/T*`、`TJ` 非零调整、换行显示操作、XObject 调用或任何映射/解析不确定都会中断，可选内容流解析失败只关闭该白名单，不影响普通文本搜索。其余同一 raw line 的多个 run 不自动拼接。跨行只连接相邻 raw line 中唯一、左基线对齐且行距合理的 run，并要求连续步方向一致，路径内保留 PDFium 原始字符索引。长行侵入另一栏横坐标、窄沟双栏、交错 y 坐标或中间夹行均不能借“水平交集”或全局 y 排序拼接；无法证明连续时返回 `not_found`/`geometry_unavailable`，不写猜测高亮。该保守模型不支持任意多栏、未经字体续接证明的同行独立片段整句、逐字形独立绘制对象、普通两行稀疏页或悬挂缩进的跨行引用、跳过中间行、Form XObject、竖排或任意内容矩阵变换；仅前述具备单栏正文上下文的首行缩进例外允许跨行；这些情况可能未定位，需真实样本评估，不能宣称所有 PDF 阅读顺序均已恢复。每条视觉行优先由字符文本矩阵 `atan2(b,a)` 确定基线，矩阵不可用时才使用首末字符原点；字符框投影到基线/法向后生成有向四边形，避免倾斜文本被轴对齐外接框过度覆盖，也不靠字形中心猜测短词方向。映射失败为 `geometry_unavailable`，扫描/图像-only PDF 为 `no_text_layer`。
- 0/1/多命中分别为 `not_found` / `located` / `ambiguous`。只有唯一 quote 且实际编辑区间可完整映射时才生成 operation；insert 固定 before，不做整段替换或重叠合并。
- 每条 finding 独立 skipped/applied，报告正文、工具提示和审计保留 source SHA-256、实际状态与候选；单条失败不阻断其他合法意见。

**交付边界**：当前几何与对象保护回归主要使用合成样本，真实授权合同、填充表单和签名文档仍为 `no-sample`。PDF clone 保留文档级对象不等于审后签名仍然有效，也不代表已实现验签、签名/表单阻断或安全隔离；这些策略需 G0-4/G0-5 与安全批准。DOCX 修订桥不生成原生 Word comment。定向倾斜文本、短词及页旋转已有回归，但 Form XObject、竖排、任意复杂文本矩阵/多栏顺序、复杂 DOCX story/关系及桌面查看器行为不在已证明的完整覆盖范围内；未定位项必须进入 skipped/审阅报告，不能伪造落痕成功。

## 核心组件

### ReviewRegistry (`registry.py`)

审查子系统的写入侧编排器，是状态变更的唯一入口：

| 方法 | 功能 |
|------|------|
| `get_or_open(conversation_id)` | 获取或创建 ReviewSet（内存缓存 + 事件重放） |
| `register_edit(conversation_id, path, before_content, after_content, ...)` | 记录一次编辑：快照基线 + 记录 head |
| `reject_path(conversation_id, path, force)` | 驳回：恢复到基线（reconcile 冲突时需 force） |
| `confirm_path(conversation_id, path)` | 确认：标记为 accepted |
| `set_decision(conversation_id, path, decision)` | 设置任意决策（proposed/accepted/rejected） |

- 线程安全：`threading.RLock` 保护所有公共方法
- 内存缓存：`_cache: dict[str, ReviewSet]` 按 conversation_id 缓存
- 全局注册表：`get_review_registry(workspace_path)` 工厂函数（按 workspace_path 单例）

### ReviewSet (`review_set.py`)

聚合根，纯状态容器，不执行 IO：

| 字段 | 类型 | 说明 |
|------|------|------|
| `id` | `str` | 格式 `rs:{conversation_id}` |
| `conversation_id` | `str` | 关联的会话 ID |
| `baseline` | `dict[str, str \| None]` | path → content_ref（None 表示新文件） |
| `head` | `dict[str, str]` | path → content_ref（最新版本） |
| `head_sha` | `dict[str, str]` | path → sha256（当前 head） |
| `decision` | `dict[str, ReviewDecision]` | path → proposed/accepted/rejected |
| `status` | `str` | open / sealed |

纯状态变更方法（无 IO）：
- `snapshot_baseline(path, content_ref)` — 仅首次快照
- `record_revision(path, content_ref, sha256)` — 记录新版本
- `set_decision(path, decision)` — 设置决策

事件溯源重建：`ReviewSet.rebuild(review_set_id, conversation_id, events)`

### ReviewEvent (`events.py`)

事件溯源记录：

| kind | payload 关键字段 | 说明 |
|------|-----------------|------|
| `open` | — | ReviewSet 创建 |
| `baseline` | path, content_ref | 基线快照（content_ref=None → 新文件） |
| `revision` | path, content_ref, sha256, session_id, tool_call_id, is_binary | 新版本记录 |
| `decision` | path, decision | 用户决策 |
| `materialized` | path, action, sha256 | 物化审计（文件已写回磁盘） |

`ReviewDecision = Literal["proposed", "accepted", "rejected"]`

序列化：`to_line()` / `from_line()` — JSON Lines 格式，每行一个事件

### FileSystemContentStore (`content_store.py`)

Content-addressable blob 存储，完整性即合约：

| 方法 | 功能 |
|------|------|
| `put(data: bytes) → ContentRef` | 写入 blob，返回 `ContentRef(sha256, ref="blobs/{sha}")` |
| `get(ref: ContentRef) → bytes` | 读取 blob，**每次重新校验 SHA-256**（IntegrityError） |
| `exists(ref: ContentRef) → bool` | 检查 blob 是否存在 |

- 存储路径：`<workspace>/.work/audit/edits/blobs/<sha256hex>`
- 原子写入：先写 `.tmp.{8hex}` 临时文件，再 `replace` 到最终路径
- 完整性保证：`get()` 每次重新计算 SHA-256，bit-rot / 静默损坏 → `IntegrityError`

### materializer (`materializer.py`)

单一原子写入路径：

- `materialize_file(workspace_path, path, content)` — content=None 时删除文件
- 实现：`tempfile.mkstemp` → `os.fdopen(fd, "wb")` → `f.flush()` → `os.fsync()` → `os.replace()`
- 保证：磁盘文件和记录决策只在事件追加失败时可能不一致（基线回滚幂等，重试即可恢复）

### reconcile (`reconcile.py`)

一致性检测状态机：

| 状态 | 条件 | 含义 |
|------|------|------|
| `MATCH` | current_sha == expected_sha | 安全物化基线 |
| `DRIFTED` | current_sha != expected_sha | out-of-band 修改，拒绝盲写（需 force） |
| `MISSING` | 文件不存在 | 按新文件/删除语义处理 |

`ReconcileState` 枚举：MATCH / DRIFTED / MISSING

### 生命周期 GC (`lifecycle.py`)

Blob 垃圾回收，基于引用计数 + 保留窗口：

| 函数 | 功能 |
|------|------|
| `collect_referenced_blobs(edits_dir)` | 从三个 ledger 收集所有被引用的 blob SHA |
| `gc_blobs(edits_dir, dry_run, older_than_days)` | 删除未被引用且超过保留期的 blob |

三个引用来源（联合构成完整活跃集）：
1. `review_events.jsonl` — content_ref / before_ref / after_ref
2. `log.jsonl` — before_ref / after_ref（office edit log）
3. `docx_review_artifacts.jsonl` — before_ref / review_docx_ref

安全规则：被引用的 blob 无条件保留；新于保留窗口的 blob 保留；仅旧且无引用的 blob 被删除

`GcReport` 数据类：workspace、referenced_count、total_blobs、kept_referenced、kept_young、planned_removals、removed、freed_bytes、dry_run

### dispatch (`changes/dispatch.py`)

单一路由点，按文件格式分派审查策略：

```python
def dispatch(fmt, *, registry=None) -> ReviewableChange:
    if fmt in ("xlsx", "pptx"): return SpreadsheetChange(fmt)
    if fmt == "docx":           return DocxChange()
    # default: text/code        return TextChange(registry)
```

### ReviewableChange Protocol (`changes/protocol.py`)

统一审查合约：

```python
class ReviewableChange(Protocol):
    kind: str
    def reject(self, intent: ReviewIntent) -> dict[str, Any]: ...
    def accept(self, intent: ReviewIntent) -> dict[str, Any]: ...
```

### ReviewIntent (`changes/intent.py`)

审查意图数据载体，传递给策略的 `reject`/`accept` 方法：

| 字段 | 说明 |
|------|------|
| `workspace_path` | 工作区路径 |
| `path` | 文件相对路径 |
| `conversation_id` | 会话 ID |
| `current_bytes` | 当前文件字节（office 场景） |
| `rejected` / `accepted` | officeDetail 子集 |
| `force` | 是否强制执行（忽略 drift） |
| `before_ref` / `before_sha` | docx 原始备份 |
| `review_docx_ref` | docx 审查产物引用 |
| `operations` | office 操作列表 |
| `author` | docx 作者标记 |

### TextChange (`changes/text_change.py`)

文本/代码文件审查策略：

- `reject(intent)` → 委托 `ReviewRegistry.reject_path()`
- `accept(intent)` → 委托 `ReviewRegistry.confirm_path()`
- 整文件级回滚：驳回时恢复到 `baseline` 的整个文件

### SpreadsheetChange (`changes/spreadsheet_change.py`)

xlsx / pptx 审查策略：

- `reject(intent)` → 调用 `revert_office_ops()` 逐条反转被拒变更
- `accept(intent)` → 保持现状（文件已是应用状态）
- 精细回滚：只反转 rejected 子集，保留后续轮次的编辑
- 冲突检测：`OfficeRevertConflict`（被拒位置被后续编辑修改）

### DocxChange (`changes/docx_change.py`)

docx 原生审查流程：

- `reject(intent)` → 抛 `OfficeEditError`（docx 驳回不是文件变更，丢弃审查产物即可）
- `accept(intent)` → 抛 `OfficeEditError`（需通过 `save_reviewed()` 显式保存）
- `build_artifact()` → 生成带 tracked-changes 的审查 docx 产物
- `save_reviewed()` → 将用户确认的 docx 内容写回工作区文件

### office_engines (`changes/office_engines.py`)

结构化 Office 编辑/回滚引擎（纯格式逻辑，无 workspace IO）：

| 函数 | 功能 |
|------|------|
| `apply_office_ops(base_bytes, fmt, operations)` | 应用操作列表到文件 |
| `revert_office_ops(current_bytes, fmt, rejected)` | 反转被拒操作 |
| `build_office_detail(base_bytes, fmt, operations)` | 构建审查 UI 的 officeDetail |
| `read_office_text(raw_bytes, fmt)` | 渲染为带 ref 锚点的纯文本 |
| `fmt_from_path(path)` | 路径 → 格式映射（.docx/.xlsx/.pptx） |
| `structured_office_fmt_from_path(path)` | 路径 → 结构化格式映射（.xlsx/.pptx） |

xlsx 操作：`set_cell`（ref: `s#N!r#Rc#C`）
pptx 操作：`set_text_frame` / `replace_run` / `replace_paragraph` / `delete_text_frame`（ref: `slide#N/tf#N`）
重叠安全：`_overlap_decision()` 检测被拒位置是否被后续编辑修改

## 关键数据流

### 文本编辑注册流

```
Tool 写入文件
  → ReviewRegistry.register_edit(conversation_id, path, before, after, session_id, tool_call_id)
    → content.put(before) → ContentRef (baseline, 仅首次)
    → rs.snapshot_baseline(path, base_ref)
    → _append(ReviewEvent kind="baseline")
    → content.put(after) → ContentRef (head)
    → rs.record_revision(path, after_ref, sha256)
    → _append(ReviewEvent kind="revision")
```

### 文本驳回流

```
用户点击 Reject
  → dispatch("text") → TextChange.reject(intent)
    → ReviewRegistry.reject_path(conversation_id, path, force)
      → rs.head_sha_of(path) → expected
      → _current_sha(path) → current
      → reconcile(current, expected)
        → DRIFTED + !force → raise ReconcileConflict
        → MATCH/MISSING → 继续
      → rs.baseline_ref(path)
        → None: materialize_file(workspace, path, None)  # 删除新文件
        → 有值: content.get(ContentRef) → bytes
               materialize_file(workspace, path, data)   # 原子恢复
      → rs.set_decision(path, "rejected")
      → _append(ReviewEvent kind="decision")
      → _append(ReviewEvent kind="materialized")
```

### xlsx 驳回流

```
用户点击 Reject (选择部分变更)
  → dispatch("xlsx") → SpreadsheetChange("xlsx").reject(intent)
    → full.read_bytes() → current
    → revert_office_ops(current, "xlsx", intent.rejected)
      → openpyxl.load_workbook(current)
      → reversed(rejected): _overlap_decision() 检测冲突
        → 安全: cell.value = d.get("before")
        → 冲突: raise OfficeRevertConflict
      → wb.save() → new_bytes
    → full.write_bytes(new)
    → tracking_store.record(FileEditRecord)
```

### docx 审查流

```
1. 生成审查产物:
  → DocxChange.build_artifact(workspace_path, session_id, path, before_ref, operations)
    → store.read_blob_bytes(before_ref) → before_bytes
    → build_docx_review_artifact(before_bytes, operations) → result
    → store.save_blob_bytes(result.review_docx_bytes) → review_docx_ref
    → store.record_docx_review_artifact(DocxReviewArtifactRecord)

2. 用户确认保存:
  → DocxChange.save_reviewed(workspace_path, session_id, path, review_docx_ref, ...)
    → store.get_docx_review_artifact() → 验证 artifact 匹配
    → _sha(current_bytes) vs before_sha → 检测 source drift
    → base64.b64decode(content_base64) → reviewed_bytes
    → full.write_bytes(reviewed_bytes)
    → store.record(FileEditRecord)
```

### Blob GC 流

```
gc_blobs(edits_dir, dry_run=True, older_than_days=30)
  → collect_referenced_blobs(edits_dir)
    → _iter_jsonl(review_events.jsonl) → content_ref, before_ref, after_ref
    → _iter_jsonl(log.jsonl) → before_ref, after_ref
    → _iter_jsonl(docx_review_artifacts.jsonl) → before_ref, review_docx_ref
    → 并集 → referenced: set[str]
  → blobs_dir.iterdir()
    → sha in referenced → kept_referenced
    → mtime > cutoff → kept_young
    → 旧且无引用 → planned_removals / removed
  → return GcReport
```

## 对外接口

### ReviewRegistry（审查注册表）

| 方法 | 返回类型 | 说明 |
|------|----------|------|
| `get_or_open(conversation_id)` | `ReviewSet` | 获取或创建 ReviewSet |
| `register_edit(conversation_id, path, before, after, session_id, tool_call_id, is_binary)` | `None` | 注册编辑 |
| `reject_path(conversation_id, path, force)` | `dict` | 驳回（恢复基线） |
| `confirm_path(conversation_id, path)` | `None` | 确认 |
| `set_decision(conversation_id, path, decision)` | `None` | 设置决策 |

### dispatch（策略分派）

| 函数签名 | 返回类型 | 说明 |
|----------|----------|------|
| `dispatch(fmt, *, registry)` | `ReviewableChange` | 按格式返回审查策略 |

### FileSystemContentStore（内容存储）

| 方法 | 返回类型 | 说明 |
|------|----------|------|
| `put(data)` | `ContentRef` | 写入 blob |
| `get(ref)` | `bytes` | 读取 blob（校验 SHA-256） |
| `exists(ref)` | `bool` | 检查是否存在 |

### lifecycle（GC）

| 函数签名 | 返回类型 | 说明 |
|----------|----------|------|
| `gc_blobs(edits_dir, *, dry_run, older_than_days)` | `GcReport` | 执行 blob GC |
| `collect_referenced_blobs(edits_dir)` | `set[str]` | 收集被引用 blob |

### office_engines（Office 引擎）

| 函数签名 | 返回类型 | 说明 |
|----------|----------|------|
| `apply_office_ops(base_bytes, fmt, operations)` | `bytes` | 应用操作 |
| `revert_office_ops(current_bytes, fmt, rejected)` | `bytes` | 反转操作 |
| `build_office_detail(base_bytes, fmt, operations)` | `list[dict]` | 构建审查详情 |
| `read_office_text(raw_bytes, fmt)` | `str` | 渲染为文本 |

## 依赖关系

- **Schema**：`prismclaw.schema.agent.review.ContentRef`、`ContentStore`
- **Schema**：`prismclaw.schema.agent.review_errors.IntegrityError`、`ReconcileConflict`、`ReviewSetNotFound`、`OfficeEditError`、`OfficeRevertConflict`、`DocxArtifactMismatch`、`DocxSourceDrift`、`OfficeBlobNotFound`
- **Schema**：`prismclaw.schema.agent.curator_types.CuratorReport`、`CycleReport`、`ReviewOutcome`
- **Toolkit**：`prismclaw.engine.toolkit.office.docx_review_native.build_docx_review_artifact`
- **Toolkit**：`prismclaw.engine.toolkit.file.tracking`（FileEditRecord、DocxReviewArtifactRecord、get_tracking_store）
- **Toolkit**：`prismclaw.engine.toolkit.file.workspace.clean_rel_path`
- **外部库**：`openpyxl`（xlsx）、`python-pptx`（pptx）

## 配置项

审查系统的运行时行为主要由代码内常量控制，暂无环境变量配置：

| 参数 | 值 | 说明 |
|------|-----|------|
| `_REVIEW_PROMPT_CHAR_BUDGET` | 60,000 | LLM 审查 prompt 字符预算（实际位于 `persistence/curator/repository.py`，批次级） |
| Blob 存储路径 | `<workspace>/.work/audit/edits/blobs/` | content-addressable blob 目录 |
| 事件日志路径 | `<workspace>/.work/audit/edits/review_events.jsonl` | ReviewRegistry 事件流 |
| GC 默认保留期 | 30 天 | `{}
