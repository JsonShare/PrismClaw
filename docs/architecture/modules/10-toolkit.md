# 10 — 工具集 (Toolkit)

## 职责概述

工具集（Toolkit）模块为 Agent 提供「手」——一组可被 LLM 调用的工具，涵盖文件读写、Bash 命令执行、目录列表、文件搜索、任务管理、用户交互等能力。模块同时提供文件观察器（FileObserver）、文件变更队列（mutation queue）和 OCR 缓存等基础设施，确保并发安全和一致性。

## 架构总览

**[查看交互式架构图](../diagrams/10-toolkit.html)**

```
┌──────────────────────────────────────────────────────────────────┐
│                        Toolkit 双层架构                           │
│                                                                  │
│  ┌─────────────────────────────────────────────────────────────┐ │
│  │                 Builtin 内置工具层                           │ │
│  │                                                             │ │
│  │  ┌──────────┐ ┌──────────┐ ┌──────────┐ ┌──────────┐      │ │
│  │  │   Bash   │ │  BashRead│ │   Read   │ │  Write   │      │ │
│  │  │ (write)  │ │  (read)  │ │  (read)  │ │ (write)  │      │ │
│  │  └────┬─────┘ └──────────┘ └────┬─────┘ └────┬─────┘      │ │
│  │       │                        │              │             │ │
│  │  ┌────┴─────┐ ┌──────────┐     │              │             │ │
│  │  │   Edit   │ │    LS    │     │              │             │ │
│  │  │ (write)  │ │  (read)  │     │              │             │ │
│  │  └────┬─────┘ └──────────┘     │              │             │ │
│  │       │                        │              │             │ │
│  │  ┌────┴────────────────────────┴──────────────┘             │ │
│  │  │           read_epoch 乐观并发控制                         │ │
│  │  └──────────────────────┬──────────────────────┘            │ │
│  │                         │                                   │ │
│  │  ┌──────────────┐ ┌────────────────────┐                    │ │
│  │  │ CancelTask   │ │  AskUserQuestion   │                    │ │
│  │  │ (skill-gated)│ │  (interactive)     │                    │ │
│  │  └──────────────┘ └────────────────────┘                    │ │
│  └─────────────────────────┼───────────────────────────────────┘ │
│                            │ 读写依赖                            │
│                            ▼                                     │
│  ┌─────────────────────────────────────────────────────────────┐ │
│  │                File 文件基础设施层                           │ │
│  │                                                             │ │
│  │  ┌────────────────────┐  ┌────────────────────────────┐    │ │
│  │  │   FileObserver     │  │  FileMutationQueue         │    │ │
│  │  │ (SHA-256 版本跟踪) │  │  (每文件 asyncio.Lock      │    │ │
│  │  │                    │  │   并发写入串行化)           │    │ │
│  │  └─────────┬──────────┘  └────────────────────────────┘    │ │
│  │            │ read_epoch                                     │ │
│  │  ┌─────────┴──────────┐  ┌────────────────────────────┐    │ │
│  │  │     GlobTool       │  │      GrepTool              │    │ │
│  │  │  (文件模式搜索)     │  │   (内容搜索)               │    │ │
│  │  └────────────────────┘  └────────────────────────────┘    │ │
│  │                                                             │ │
│  │  ┌────────────────────┐                                    │ │
│  │  │    OCR Cache       │                                    │ │
│  │  │ (stat指纹缓存)     │                                    │ │
│  │  └────────────────────┘                                    │ │
│  └─────────────────────────────────────────────────────────────┘ │
└──────────────────────────────────────────────────────────────────┘
```

## 核心组件

### BashTool

```python
# builtin/bash.py
class BashTool:
    name = "bash"
    tool_class = "write"
    # 每次调用都是独立 shell，不保留 cwd/变量
    # blocking_budget_ms: 15 秒上限
    # hard_timeout: 强制终止
    # 软超时时 detach
    # 执行: runtime.bash()
```

每次 bash 都是新 shell。BashTool 只解析当前活动技能的相对描述符；RuntimeExecutor 在执行端校验技能并生成初始化语句，目录由实际沙箱内 shell 创建，HTTP 与进程内传输使用同一契约：

- **解释器**：实际 RuntimeExecutor 使用 runtime-agent 的 `sys.executable` 设置 `PRISMCLAW_PYTHON`，并把其 bin 目录前置到 `PATH`；HTTP app 不传递自己的宿主 conda 路径。解释器不可执行时在用户命令前以 127 退出，不静默换用其他 Python。
- **技能路径**：BashTool 从当前 `SkillView` 的 active identities 解析唯一 manifest，只发送 `source=assets|workspace` 与根内相对 `SKILL.md` 路径；执行端解析真实路径并再次限制越界。`PRISMCLAW_SKILL_REF`、`PRISMCLAW_SKILL_DIR` 和 `SKILL_DIR` 在 shell 内导出。多技能未消歧时为空，可通过 bash 的 `skill_ref` 参数在当前活动/可见身份内指定；不新增持久化 `skill_dir`。
- **依赖目录**：`PRISMCLAW_SKILL_CACHE` 是当前技能在 workspace `.work/cache/projects/<expert__skill>/` 下的项目父目录；`PIP_TARGET` 指向其 `site-packages`，可写目录优先于全局 `/runtime/skills/<slug>` 只读补充，并保留 `/runtime/skills/_default` 作为旧共享安装的只读回退（不写入）。全局 runtime 不进入每次命令的 `mkdir -p`，避免只读挂载导致整条命令中断。
- **Python 依赖声明**：技能 `metadata.prismclaw.requires.python` 使用 `{package, import}`（如 `beautifulsoup4` → `bs4`）声明依赖。执行端探测 import，缺失时输出当前解释器与 `"$PRISMCLAW_PYTHON" -m pip install <package>` 诊断；不自动联网安装。成功探测按解释器、依赖集合和 target 状态短时缓存，缺失结果不缓存。
- **会话路径**：`PRISMCLAW_WORKSPACE` 是执行端工作区根；bwrap 内该值为 `/workspace`，宿主机/进程内执行时为真实根。`PRISMCLAW_SESSION_DIR`、`PRISMCLAW_TOOL_RESULTS_DIR`、`PRISMCLAW_OUTBOX_DIR` 等指向当前会话。模型 cd 到 workspace 根后继续使用会话相对路径并失败时，bash 只追加路径提示，不改写命令、不移动文件。bwrap 保留镜像已有的 `PYTHONPATH`/`NODE_PATH`，技能作用域路径在其后前置，不能被硬编码 `_default` 覆盖。

### 结构化 Office 交付工具

`engine/toolkit/office/` 将特定业务交付收敛为“结构化输入 → 受限 IR → OfficeCLI → 回读/渲染验收 → 唯一发布”，而不是让模型逐段拼 shell。共享导出编译器 (`engine/document/export/compile.py`) 对所有 DOCX 统一落实中文排版契约：`Normal` 基样式写入 `kinsoku=true` 与 `lang.ea=zh-CN`（避头尾、CJK 字体槽选择，子样式经 basedOn 继承）；固定布局表格在 `tblGrid` 之外为每个单元格输出显式 `tcW`（含 colspan 跨度求和）与 `vAlign=top`，避免只有栅格时部分阅读器把无内容单元格收缩成零宽。

- `submit_document_review`：profile 驱动的文档审阅提交入口。核心提供公共 findings/action 协议、动态 JSON Schema、附件 SHA 绑定、DOCX/PDF/TXT 定位与落痕、通用报告/批注渲染、唯一发布和审阅回执；专家技能的 `review_profile.json` 声明业务字段、提示、报告文案与标签，不加载专家 Python 插件。该工具为 `skill_gated + main_only`，一个 task 只绑定一个 qualified skill profile。
- `submit_discussion_sheet`：仅在用户明确要求一页讨论单/可打印 MDT 表/Word 讨论稿时由临床病例技能选用，普通病例问答不强制 docx。输入限定九类摘要事实、1–6 条候选（v1 一页模板固定上限）及可选意见；`not_provided` 不得携带阴性或正常描述，topic 唯一，摘要只接受规范 list。
- 讨论单使用 `discussion_candidates/discussion_notes` 专用固定表格布局，不开放通用 colspan/rowspan/任意列宽。候选表四列栅格固定为 `2160/2360/2360/2146` twips（首列容纳序号、加粗病名与来源），意见表单列 `9015` twips，两类表单均使用 60 twips 紧凑单元格内边距。九类摘要合并为单个 8pt 紧凑段落（标签加粗、全角分隔），候选与来源字段为单行文本，换行或控制字符在生成前拒绝；预置 `discussion_notes` 接受换行分隔的多条意见（空行忽略，每条仍须为单行），映射为同一段内的 `w:br` 换行。章节使用固定中文标题「候选病因」「讨论意见」与零缩进 12pt 加粗 `DiscussionHeading` 样式，文末不写内部编号或结束标记。发布前执行 IR 一致性与四列结构检查，末行四列内容由 OOXML 回读精确核对；PDF 阶段是**纯矢量几何门，不读取 PDF 文本层**：用 PDFium 枚举路径包围盒，把候选表单元格按纵向中心聚类为行带，要求恰好「表头 + N 个候选行」共 N+1 个四列行带且四列起点跨行列一致（容忍 LibreOffice 缺中文字体时的豆腐块与 ToUnicode 缺字），意见区要求恰好三个紧密堆叠的 451pt 整行宽空框、总书写高度达标且未越页底，并校验候选表行带整体位于意见区上方，最后要求 LibreOffice 渲染为单页。该矢量门在安装 Noto CJK 的 Linux 容器/CI 与缺中文字体的宿主 macOS 上结论一致；`tests/engine/toolkit/test_discussion_delivery.py -m render` 承担真实 OfficeCLI+LibreOffice 的 N=1..6 参数化渲染矩阵，矢量聚类另有合成矩形与舍入抖动单元测试。source_refs/预置意见中的普通同名词不能跨区域替证，内容门始终以 OOXML 精确回读为准；渲染器不可用为 `unverifiable`，候选行带数量不符、列起点错位、意见区缺失、超页或裁切为 `failed`，均不发布。
- 每次提交使用唯一 `tool_results/<job_id>` 与 `outbox/<job_id>` 目录，硬链接 no-replace 发布，失败清理不递归删除外来文件。成功后返回最终文件 SHA-256 与完整 `delivery_verification`，由主 loop 的现有 evidence 落账，并通过当前 loop 的 `completion_reviewer` 按物理路径去重后追加该 exact 文件的 `file_exists/file_nonempty/template_verified(discussion-sheet-v1)` 准则；义务登记失败会明确报告“已发布但回执不完整”，不伪装成未发布或成功。该工具为 `main_only`：子 loop 不记录主完成证据台账，因此治理面隐藏且执行期拒绝子代理直接提交，成员返回材料后由主代理统一发布。不设置技能级全局讨论单契约，避免普通问答被 outbox 义务劫持。

### ReadTool

```python
# builtin/file_tools.py
class ReadTool:
    name = "read"
    tool_class = "read"
    # 分页读取: DEFAULT_PAGE_LINES = 2000
    # MAX_LINE_LENGTH = 2000
    # read_epoch (SHA-256) 乐观并发控制
    # 同工具内分支（不再是独立工具）：图片 → read_image 视觉分支；
    #   文档（.pdf/.docx/.xls/.md/.rst/.rtf/.odt/.ods/.odp/.epub/.ofd/.html/
    #   .htm/.mhtml/.mht/.csv/.tsv）→ read_office 按页分支；
    #   结构化 Office（.xlsx/.pptx）→ 保留结构锚点的行式读取 + 内嵌图片清单
```

### 文档按页读取（document_reader）

```python
# toolkit/office/document_reader.py — 解析层唯一真源
DOC_FORMATS                       # 扩展名 → fmt，全仓唯一表
PAGELESS_FORMATS                  # 无页概念格式集合（恒第 1 页；
                                  #   pdf/odp/epub/ofd 有真实页号，不在此列）
Block(kind, page, index, text, rows, source_path, mime_type, is_ocr)
open_doc(raw, fmt, *, workspace_path, source_rel_path)   # pdf: pdfium；docx: python-docx；
                                                          # markdown: str；其余: DocHandle
parse_page(doc, page)             # 只取文本层，不外发；DocHandle 直接返回预解析块
render_page_images(doc, pages)    # 锁内把页渲染为 JPEG，供锁外 OCR（仅 PDF）
render_page_image(doc, page)      # 单页渲染（单页 vision 读取用）
build_ocr_page_blocks(...)        # OCR 文本 → 块（短文本附页面图）
render_blocks(blocks, hash8, tier, start, char_budget) -> (text, Cursor | None)
render_blocks_by_page(...)        # 批量读取：按页装填预算
parse_locator("doc:{h}/p{n}/b{n}@{tier}[/c{n}]") -> Cursor   # 1-based 自校验
cache_dir / ensure_cache / load_page / save_page             # 会话级单页 JSON 缓存
search_blocks(...)                # grep 的文档分支，只扫已解析页
```

- 定位符 `doc:{hash8}/p3/b7@text`：`hash8` 为内容哈希前 8 位，块号以 text 档为唯一权威。
- 缓存落 `<root>/.work/cache/doc/<sha1前16>/`，单页 JSON + `meta.json`（身份字段 + 页摘要）；旧代码回滚后静默忽略，由 `workspace_gc` 回收。
- pdfium 原生库非线程安全（并发 `get_textpage`/`render` 会 SIGABRT），全部调用经模块级锁串行化；页文件与其摘要成对落盘，共用一把缓存锁。
- 写入侧拒绝模型改写缓存：`WorkspaceResolver.resolve_within(for_write=True)` 按物理路径拒绝任何 `.work/` 目标。

### WriteTool

```python
# builtin/file_tools.py
class WriteTool:
    name = "write"
    tool_class = "write"
    # 二进制扩展名阻断（_blocked_binary_extension）
    # review registry 集成
    # read_epoch 跟踪
```

### EditTool

```python
# builtin/file_tools.py
class EditTool:
    name = "edit"
    tool_class = "write"
    # old_string → new_string 替换
    # read_epoch 验证（乐观并发）
    # Python 语法检查
    # 模糊匹配提示
    # review registry 集成
```

### ListDirectoryTool

```python
# builtin/file_tools.py
class ListDirectoryTool:
    name = "ls"
    tool_class = "read"
    # 执行: runtime.fs_list()
```

### SubagentControlTool

```python
# engine/subagent/control_tool.py
class SubagentControlTool:
    name = "subagent_control"
    tool_class = "write"
    skill_gated = False
    # status / list / interrupt / send / resume / close
    # 除 list 外必须同时提供 (agent_id, task_id)
```

### AskUserQuestionTool

```python
# builtin/task_tools.py
class AskUserQuestionTool:
    name = "AskUserQuestion"
    tool_class = "read"
    requires_interactive_user = True
    # 1-4 个问题，每个 2-4 个选项
```

### GlobTool

```python
# file/glob.py
class GlobTool:
    name = "glob"
    tool_class = "read"
    # 执行: runtime.fs_glob()
    # max_results = 100
    # 工作区边界强制
```

`glob` 只返回文件，结果为 `{found, paths, count, truncated}`。`paths` 统一为可直接传给 `read` 的虚拟路径：当前会话使用 `inbox/`、`outbox/`、`context_blocks/`、`tool_results/` 短前缀，其他会话使用 `sessions/<sid>/...`，项目文件使用 `project/...`。`grep` 的 `matches[].path` 使用同一规范。零匹配时 `found=false`、`count=0`，属于正常结果；搜索根不存在、越界或运行时失败仍返回工具错误，不能解释为“没有文件”。

用户提到此前上传的材料时，通过 `glob(path="sessions", pattern="**/*关键词*")` 搜索当前工作区所有会话的上传与引用目录（含 `inbox/.refs/`），必要时搜索 `project/`；只有已知产物可能在 `outbox/`、`tool_results/` 时才搜索这些目录。默认不跨工作区。

`read` 对确实不存在的路径返回 `found=false` 的正常结果；越界、权限和运行时错误仍为工具错误。未找到材料只表示当前解析区域没有可读取目标，不表示用户从未上传，也不应中断可基于已有事实继续的任务。若裸路径按会话约定落到 `outbox/` 后未命中、而项目区确实存在同名文件，结果额外返回 `suggested_path="project/..."` 与改用提示；工具不会自动跨区改读，以免混淆会话产物和用户项目文件。

会话目录由 `session_root(ctx)` 统一解析：只要存在 `session_id`，优先基于 `ToolContext.workspace_path`（RunPreparer 已解析且实际用于边界检查的工作区根）调用 `session_dir_in`，不再要求可选的 `user_id/workspace_id` 同时存在；只有缺少 `workspace_path` 的旧调用方才回退到 `resolve_session_dir(user_id, workspace_id, session_id)`。因此 headless、测试及只注入工作区路径的内部运行也能正确使用 `outbox/`、`tool_results/`。静态专家包的只读 `references/` 仍只从 `Path.home()/.prismclaw/assets` 放行，不属于工作区写入例外。

### GrepTool

```python
# file/grep.py
class GrepTool:
    name = "grep"
    tool_class = "read"
    # 执行: runtime.fs_grep()
    # max_matches = 250
    # case_sensitive 选项
```

### FileObserver

```python
# file/file_observer.py
class FileObserver:
    # 跟踪 FileVersion(read_epoch=SHA-256, line_count)
    # VersionCheck 枚举: OK / STALE / UNKNOWN
    # sync_to_dict() / sync_from_dict() 序列化
```

每次 `ReadTool` 读取文件后，FileObserver 记录文件的 SHA-256 摘要和行数。后续 `EditTool` / `WriteTool` 写入前检查 `read_epoch`，若不一致则拒绝写入（乐观并发控制）。

### FileMutationQueue

```python
# file/file_mutation_queue.py
def with_file_mutation_queue()   # 每文件 asyncio.Lock 串行化并发写入
def clear_mutation_queues()      # session 结束清理
```

确保同一文件的并发写入操作按序执行，避免竞态条件。

### OCR 缓存

```python
# file/ocr_cache.py
def ocr_cache_path()      # 基于 stat 指纹的缓存路径（.extracted/.ocr_cache/）
def read_ocr_cache()      # 读取缓存
def write_ocr_cache()     # 写入缓存
```

缓存键基于文件的 stat 信息（mtime + size）自动失效，避免重复 OCR 处理。文档解析缓存另有一套（见下），键是文件内容哈希，不依赖 stat。

图片识别入口是 `read_image.recognize_image(path, data, question, workspace_path)`；`DEFAULT_QUESTION` 是唯一可缓存的提问（自定义提问的回答不复用）。

### 辅助常量与函数

```python
# builtin/file_helpers.py
BASH_DEFAULT_TIMEOUT_SECONDS = 120.0
_READ_DEFAULT_PAGE_LINES = 2000
_BASH_READBACK_MAX_CHARS = 200_000

_blocked_binary_extension()    # 阻断 Office/PDF/ODF/EPUB/RTF/MHTML 等二进制格式的文本写入
_binary_write_guidance()       # 提供替代方案提示
build_file_change()            # difflib hunk 计算（UI artifact），大文件截断
```

```python
# builtin/tool_helpers.py
_is_ask_user_question()
_extract_file_paths_from_tool_calls()
_clarify_timeout()
_build_budget_warning_message()
_entry_to_llm_dict()
```

## 关键数据流

### 文件读取 → 编辑流（乐观并发控制）

```
ReadTool.execute()
  → 读取文件内容
  → FileObserver 记录 read_epoch = SHA-256(file_content)
  → 返回内容 + read_epoch

EditTool.execute(old_string, new_string, read_epoch)
  → FileObserver 检查: VersionCheck
    → STALE: 拒绝编辑，返回文件已变更错误
    → OK/UNKNOWN: 继续
  → with_file_mutation_queue(file_path):
    → 执行 old_string → new_string 替换
    → Python 语法检查（.py 文件）
    → 更新 FileObserver read_epoch
  → build_file_change() 计算 diff hunk
  → 写入 ui_artifact
```

### Bash 命令执行流

```
BashTool.execute(command, blocking_budget_ms)
  → _clarify_timeout() 计算 hard_timeout
  → runtime.bash(command)
    → 持久 PTY 会话中执行
    → 软超时: detach（进程继续运行）
    → 硬超时: 强制终止
  → _build_budget_warning_message()（超限时）
```

### 文件搜索流

```
GlobTool.execute(pattern)
  → runtime.fs_glob(pattern)
  → max_results=100 截断
  → 工作区边界校验

GrepTool.execute(pattern, case_sensitive)
  → runtime.fs_grep(pattern)
  → max_matches=250 截断
```

### OCR 缓存流

```
ReadTool 检测到图片 → 走视觉分支（read_image）
  → ocr_cache_path(file_path)  # stat 指纹 → 缓存键
  → read_ocr_cache()           # 命中 → 直接返回
  → 未命中 → 调用视觉端点 → write_ocr_cache()
```

文档内嵌图不自动 OCR：图片块只返回路径，由模型显式 `read` 该图片触发。

### 文档读取流

```
ReadTool → 后缀命中 DOC_FORMATS
  → read_document_branch()
    → resolve_within() + runtime.read_bytes()
    → cache_dir()  # 内容 sha1 前 16 位
    → ensure_cache()  # 身份字段不符则整目录重建
    → _page_blocks()  # 缓存优先（text 可读则用 text，否则回退 vision）
    → render_blocks() / render_blocks_by_page()  # 超预算时给 after 游标或「下一页」
```

PDF 扫描页：`_ocr_pdf_page()` 在 `_PDFIUM_LOCK` 内渲染 JPEG，锁外经进程级 `Semaphore(8)` 调视觉模型转录，结果以文本块（`is_ocr=True`）落缓存；临时失败不落缓存。

`_vision_chat()` 是唯一的视觉调用出口，持 `_OCR_SEMAPHORE`。`finish_reason=length` 视为失败并返回错误、不落缓存（截断文本当完整页用会静默丢内容）。

docx 内嵌图按 `pic:spPr/a:xfrm/@rot` 的声明角度旋转后落盘：`word/media/` 存的是未旋转位图，Word 里的旋转只写在 xfrm 上。丢了这个信息，视觉模型会读到倒转 90° 的扫描件并猜造数值。EXIF 方向不做处理（vLLM 已按 EXIF 转置）。

xlsx/pptx 走同一约定：`structured_office_images()` 按 `sheet→drawing→media` / `presentation→slide→media` 的关系链取内嵌图，读 `xdr:pic`、`p:pic` 下的 `a:xfrm/@rot`（同为 1/60000 度）还原后落盘，以 image 块追加在锚点文本之后（`page` 为工作表号/幻灯片号）。锚点文本（`s#S!r#Rc#C`、`slide#N/tf#M`）不变，编辑工具依赖该定位。附件预览复用同一函数。

`grep` 命中同一批后缀时改走 `search_blocks()`，只扫已解析页（text 与 vision 两档每页取一个权威来源）并在响应里声明 `coverage`。

### 并发写入保护流

```
多个并发 EditTool/WriteTool 请求同一文件
  → with_file_mutation_queue(file_path)
    → 每文件 asyncio.Lock 串行化
    → 逐个执行写入操作
  → clear_mutation_queues()  # session 结束清理
```

## 对外接口

| 接口 | 类型 | 工具类 | 说明 |
|------|------|--------|------|
| `BashTool` (name=`bash`) | 工具 | write | 持久 PTY Bash 执行 |
| `ReadTool` (name=`read`) | 工具 | read | 分页文件读取 + read_epoch；文档按页 + 块坐标 |
| `WriteTool` (name=`write`) | 工具 | write | 文件写入 + 二进制阻断 |
| `EditTool` (name=`edit`) | 工具 | write | 字符串替换编辑 + 并发控制 |
| `ListDirectoryTool` (name=`ls`) | 工具 | read | 目录列表 |
| `GlobTool` (name=`glob`) | 工具 | read | 文件模式搜索 |
| `GrepTool` (name=`grep`) | 工具 | read | 文件内容搜索；文档后缀走块级检索 |
| `SubagentControlTool` (name=`subagent_control`) | 工具 | write | 子代理状态查询、中断与协作（main_only） |
| `AskUserQuestionTool` (name=`AskUserQuestion`) | 工具 | read | 用户问答交互 |
| `FileObserver` | 基础设施 | — | SHA-256 文件版本跟踪 |
| `with_file_mutation_queue()` | 基础设施 | — | 并发写入串行化 |

## 依赖关系

```
工具集模块
  ├── engine.runtime           — BashRuntime（bash/fs_list/fs_glob/fs_grep）
  ├── engine.security.sandbox  — 沙箱策略与路径校验
  ├── engine.services.review   — review registry（WriteTool/EditTool 集成）
  ├── schema.agent             — ToolContext, ToolResult
  ├── engine.security.gate     — ParallelTaskExtras / TaskRuntimeContext（ToolContext）
  ├── persistence.session      — session 存储（OCR 缓存路径）
  └── infra.settings           — 配置
```

## 配置项

| 配置 | 位置 | 说明 | 默认值 |
|------|------|------|--------|
| `BASH_DEFAULT_TIMEOUT_SECONDS` | `file_helpers.py` | Bash 默认超时 | `120.0` |
| `_READ_DEFAULT_PAGE_LINES` | `file_helpers.py` | ReadTool 分页行数 | `2000` |
| `_BASH_READBACK_MAX_CHARS` | `file_helpers.py` | Bash 回显最大字符数 | `200_000` |
| `MAX_LINE_LENGTH` | `file_tools.py` (ReadTool) | 单行最大长度 | `2000` |
| `blocking_budget_ms` | BashTool 参数 | 阻塞预算上限 | `15000` |
| `max_results` | GlobTool | 搜索结果上限 | `100` |
| `max_matches` | GrepTool | 匹配结果上限 | `250` |
