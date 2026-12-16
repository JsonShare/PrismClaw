# 后端静态闸门：mypy strict + ruff

两道闸门同一套思路：**先把存量清到 0，再接线，不留 baseline**。

| 闸门 | job | 命令 | 范围 |
|---|---|---|---|
| 类型 | `backend-types` | `python -m mypy src/prismclaw` | `src` 825 文件，`strict` |
| Lint | `backend-lint` | `python -m ruff check src --select E,F,I,UP,B` | `src` |

mypy 部分（§1–§4）写在前面，ruff 部分见 §5。

## 1. 为什么要有这道闸门

不是"为了类型洁癖"，而是两次已发生的实测事故：

| 事故 | 表现 | mypy 能否提前发现 |
|---|---|---|
| `DefaultContextEngine(compaction_config=...)` | 后端启动即崩（error.log 10:15、11:51 两次） | **能**，`[call-arg]` |
| `SummaryEngine(chunk_token_budget=...)` | 构造即抛 `TypeError`，被 `except Exception` 吞成 warning，LLM 归档摘要 **100% 静默失效** | **能**，`[call-arg]` |

两次都是"重构时改了一处、漏改一个入口"。第二次尤其危险：不崩、不报 ERROR，只是功能悄悄降级，靠读日志才发现。

在此之前 CI 有 8 个 job（分域测试 + grep 型闸门），**没有任何类型检查**。

## 2. 现状：零容忍，没有 baseline

`.github/workflows/tests.yml` 的 `backend-types` job 直接跑：

```bash
cd backend && python -m mypy src/prismclaw
```

`pyproject.toml` 里 `strict = true`，825 个源文件。**当前 0 错误**，任何新增错误都会让 CI 变红。

历史：存量曾达 115 条 / 38 个文件。先用一份「只降不升」的 baseline 冻结，分 5 批清完（提交 `aaf3635`），随后删掉 baseline 与比对脚本 `scripts/check-types.py`——**闸门从"只拦新增"升级成"全量必须干净"**。

不保留 baseline 的理由：

- **它会吃掉信息**：比对脚本只打印 `文件:行 [错误码]`，mypy 原生的 `note`（例如 `"execute" defined in ...`）被打掉，排查时反而要多跑一次。
- **它会制造误解**：一个空 baseline 文件长期存在，下一个人会以为"还有存量可以加进去"。
- **不需要它也能挡住静默失效**：`python -m mypy` 在解释器没装 mypy 时非零退出，不会被读成"很干净"。

**版本必须精确 pin**（`mypy==2.1.0`，在 `dev` extra 里）。mypy 每个 minor 都会改推断规则，浮动版本会让闸门在没有任何代码改动的情况下变红或变绿。

## 3. 清存量时最重要的一条约束

抽了 12 处最可疑的错误（union-attr、assignment、arg-type、词汇表不一致），**0 处是运行期缺陷**。原因很清楚：这套代码在运行时做了大量防御——`getattr` 兜底、`isinstance` 前置、宽 `try/except`。**这些防御正是 mypy 报错的来源**。

由此得出：

> 清存量时，**不允许把"容错"改成"假设"**。为了让 mypy 闭嘴而把 `getattr(x, "f", None)` 换成 `x.f`、把宽 `except` 收窄，等于把今天的软失败改写成明天的硬崩溃——净负收益。

正确的改法是**让收窄可被静态证明**：

| 反模式（mypy 看不见） | 正确改法 |
|---|---|
| `getattr(_e, "role", None) == "assistant"` 之后读 `_e.content` | 循环里 `continue` + 一次性取 `_content` |
| `images.append(ordered[-1])`（list 元素是 union） | 先落 `normalized_image` 再 append 两次 |
| 同一函数里 `identity` / `path` / `outcome` 复用于不同形状 | **改名**，不是加 `cast` |
| `if result.is_error or modifier is None` 之后读父对象的其他字段 | 先判父对象 `runtime_control is None`，再判子字段 |
| 用 `SimpleNamespace` 当替身 | 真实 `@dataclass`（`SimpleNamespace` 单独能过结构检查，放进 union 后不能） |
| Protocol 成员用可变属性声明 | 只读 `@property`（否则 frozen dataclass 不满足该协议） |

判断不了的就保留错误、写进 `# type: ignore[code]` 并注明理由——**逐条豁免比全局 baseline 更精确**。

## 4. 不做的事

- **不为了清零而改运行时行为**（见 §3）。
- **不对 `tests/` 跑类型检查**：测试里大量假对象与 `SimpleNamespace`，strict 化收益低、噪音高。
- **不把 `strict` 拆成 per-module 白名单**：`[[tool.mypy.overrides]]` 的 per-module `strict` 在混合模式下有已知的推断差异，且会让"哪些目录已达标"分散在配置里。
- **不引入 `mypy-baseline` 等外部工具**：本项目 CI 已有"自己写闸门脚本"的风格，但存量清零后连自写的脚本也不需要了。

## 5. 第二道闸门：ruff（`src` + `tests` 的 E/F/I/UP/B）

同一套做法：`src` 的 `E,F,I,UP,B` 存量 20 处（9×E501、7×I001、2×UP017、1×UP035、1×B904）
清到 0 后接线，命令就是本地跑的那条，没有 `--diff-against`、没有 baseline。

**为什么是显式 `--select` 而不是 pyproject 的全量 `select`**：全量里剩下的 88 处
分两类，都不能靠"清"解决——

| 规则 | 处数 | 为什么不能清 |
|---|---|---|
| `N815` | 56（`schema/document/types.py` 47、`app/web/routers/documents.py` 6、其余 3） | 是**外部契约**：HTTP/JSON 字段名（`contentHash`、`nodeIds`），改成 snake_case 就是破坏 API |
| `ANN401` | 19 | `Any` 在若干边界（插件协议、JSON payload、运行时返回值）是**有意为之**，逐个判定才能动 |
| `ASYNC240` | 5 | `Path.exists()` 等阻塞调用在 async 函数里，属性能问题不是错误，改了要配 `asyncio.to_thread`，牵动语义 |
| `SIM102/105/108/118`、`N803` | 8 | 可改，但纯风格，优先级低于上面三行 |

所以闸门先钉死"今天就能强制"的部分；`ruff check src`（全量）仍然会列出那 88 处，
这是**有意保留的可见性**——它们没被忽略，只是还没被强制。

**`tests/` 已接入**：格式化后存量 78 处（`E501` 63、`I001` 8、`E402` 6、`UP035` 1）已清零，
闸门从 `ruff check src` 扩成 `ruff check src tests`。清法按项算，没有一条靠 `# noqa`：

| 规则 | 处数 | 修法 |
|---|---|---|
| `I001` / `UP035` | 9 | `ruff check --fix`（import 排序、`collections.abc` 迁移） |
| `E402` | 6 | `tests/engine/test_session_view.py` 里有个 helper 被夹在 import 块中间，把 helper 挪到 import 块之后 |
| `E501` | 62 | 拆成隐式拼接，断点选在词/句边界（`prismdoc_layout_probe` 33、`docx_effective_styles` 17、`pdf_layout_probe` 10、`audit_document_assets` 1、`test_streaming_refactor` 1） |
| `E501` | 1 | `test_token_estimator.py` 的分节注释横线过长，缩短横线 |

62 处拆行是脚本按 token 边界做的（CJK 宽字符按 2 计宽，f-string 只在 `{}` 之外断），
逐个文件用「相邻字符串常量先折叠再比 `ast.dump`」验证：拆分前后字符串内容完全一致。
`tests/engine/document` + 两个相关文件全量 **249 passed**。

**`ANN` 仍不接**：`tests` 侧 `ANN201/001/202` 合计 2057 处（缺函数返回/参数注解），
是测试夹具的固有形态、不是缺陷，与类型闸门"不对 tests 跑 strict"同一判断。
所以 `select` 保持显式的 `E,F,I,UP,B`，不切 pyproject 全量。

**版本同样精确 pin**（`ruff==0.15.14`）：ruff 每个 minor 都会往既有规则组里加新规则，
浮动版本会让闸门在没有任何代码改动的情况下变红。

这一轮顺手修掉的真缺陷（不是风格问题）：

- `tests/engine/trajectory/test_projection_audit.py` 的 `main()` 调用了 4 个**已改名**的
  测试函数——作为脚本执行必然 `NameError`；同一文件的 `sys.exit(1)` 在 pytest 里
  会中断整个会话而不是让一条用例失败，改成 `assert`。
- `tests/engine/subagent/test_subagent_tool_collaboration.py` 的 `SubagentCollaborationService`
  只出现在注解里，靠 `from __future__ import annotations` 才没在运行时炸——补上 import。
- `document/numbering.py` 的生成头与 `scripts/compile/document_style.py` 的模板同步缩短
  （原来 107 字符），`--check` 仍一致。

### 5.1 格式闸门：`ruff format --check src tests`

格式化是**第三类**检查，与前两道不同：它不看语义风险，只要求同一段代码在全仓只有一种写法。
此前它从未接过闸门，仓库存量 `src` 143 个文件 + `tests` 114 个文件不符合规范——同一段代码在
不同文件里被手写成两种样子，review 噪音盖过实质改动。一轮对齐后全仓 1126 个文件零差异。

**为什么格式覆盖 `src + tests` 而 lint 只卡 `src`**：格式化的失败模式是"意见分歧"而不是"潜在 bug"，
统一成本极低、收益是全仓一致；lint 的失败模式是"这条规则值不值得为它改代码"，`tests` 侧的
`ANN` 存量就是典型的不值得。两者口径不同，不该绑在同一个路径范围上。

**零语义变更怎么证**：对 257 个由格式化改动的 `.py` 文件逐个比对
`ast.dump(ast.parse(...))` 与 HEAD 版本。256 个完全一致；1 个不同——
`tests/test_streaming_refactor.py` 是 docstring 内空行的行尾空格被 formatter 去掉
（formatter 既定行为，只改 docstring 字符串值，无运行时影响）。
`.prismclaw/**` 下两个文件按 `exclude` 配置不参与格式化，其工作区改动与本轮无关。

**格式化暴露的一个真问题**：`tests/engine/document/test_document_style_contract.py` 断言
`scripts/compile/document_style.py --check` 的生成物与磁盘逐字节一致。格式化重排了
`document/export/theme.py` 与 `document/numbering.py`，于是生成器输出（模板里手写的空行数）
与被格式化的文件不再相等——**生成物与格式化天生冲突**。修法不是把这两个文件排除出格式化，
而是让模板产出格式化后的形状：补上 docstring 后与类定义前的空行。现在生成器输出与
`ruff format` 结果逐字节一致，`--check` 幂等，格式闸门和生成物闸门同时成立。

**版本对格式同样敏感**：用 0.15.22 跑完 `ruff format` 后，pin 的 0.15.14 仍要求重排
`src/subpackages/{legal,medical}/_manifest_generated.py`。格式化与 lint 必须用同一 pin 版本的
ruff 执行，否则本地"已格式化"在 CI 上会变红。

