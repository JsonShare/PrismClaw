# 后端类型闸门：mypy strict 全量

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
