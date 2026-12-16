# 后端类型闸门：分批接入 mypy

## 1. 为什么要有这道闸门

不是"为了类型洁癖"，而是两次已发生的实测事故：

| 事故 | 表现 | mypy 能否提前发现 |
|---|---|---|
| `DefaultContextEngine(compaction_config=...)` | 后端启动即崩（error.log 10:15、11:51 两次） | **能**，`[call-arg]` |
| `SummaryEngine(chunk_token_budget=...)` | 构造即抛 `TypeError`，被 `except Exception` 吞成 warning，LLM 归档摘要 **100% 静默失效** | **能**，`[call-arg]` |

两次都是"重构时改了一处、漏改一个入口"。第二次尤其危险：不崩、不报 ERROR，只是功能悄悄降级，靠读日志才发现。

而 CI 现在有 8 个 job（分域测试 + grep 型闸门），**没有任何类型检查**。

## 2. 机制：baseline 只降不升

直接 `mypy --strict` 接 CI 会长期全红（存量 115），团队只会把它关掉。所以先冻结存量、只拦新增。

```bash
python scripts/check-types.py          # 比对，有新增则非零退出
python scripts/check-types.py --update # 清完一批后收缩基线
```

**键的选取是关键**：`相对路径|错误码` → 条数，**刻意不含行号**。mypy 行号随任何编辑漂移，拿它做键会让 baseline 一改就失效、误报成灾。代价是"修一条、同文件新增同码一条"不报警——可接受，因为终点是清零，不是永远靠 baseline 兜着。

**只降不升是机制保证的，不是口头约定**：手工删掉一条基线条目，那两条错误立刻变成"新增"→ 变红（已实测）。想让 CI 变绿只能真的修掉代码。

实测四场景：

| 场景 | 结果 |
|---|---|
| 当前状态 | `[OK] 无新增（基线 115，当前 115）`，exit 0 |
| 人为插入 `_BAD: int = "x"` | `[FAIL] 新增 1 个`，打印文件:行 + 消息，exit 1 |
| 撤销 | 恢复 OK，exit 0 |
| 删掉一条基线条目 | 反而 `[FAIL] 新增 2 个`，exit 1 |

## 3. 现状实测

`mypy src/prismclaw`：**115 errors / 38 files / 825 源文件**，耗时约 29s。

| 目录 | 总计 | 纯注解类 | 需逐条判断 | 主要错误码 |
|---|---:|---:|---:|---|
| `engine/execution` | 35 | 3 | 32 | union-attr 13, assignment 12 |
| `engine/subagent` | 31 | 3 | 28 | arg-type 9, union-attr 7 |
| `app/web` | 17 | 13 | 4 | no-untyped-def 10 |
| `engine/document` | 14 | 10 | 4 | type-arg 6, union-attr 4 |
| `engine/toolkit` | 9 | 2 | 7 | arg-type 4 |
| `infra` | 3 | 2 | 1 | unused-ignore 2 |
| `engine/experts` / `engine/runtime` / `infra/config` | 各 2 | 0 | 各 2 | arg-type, assignment, misc |

纯注解类（`no-untyped-def` / `type-arg` / `var-annotated` / `no-any-return` / `unused-ignore` / `import-untyped`）共 **33 条**，改注解即可，零行为变更。其余 **82 条**需逐条读代码判断。

### 抽样结论（重要，且反直觉）

抽了 12 处最可疑的（union-attr、assignment、arg-type、词汇表不一致），**0 处是运行期缺陷**：

- `response_handling.py:149`：循环里有 `getattr(_e, "role", None) == "assistant"` 过滤，只有 MessageEntry 有 `content`——逻辑安全，mypy 推断不到 `getattr` 的收窄。
- `office.py:53`：`item = result.get("item") if isinstance(..., dict) else {}`，运行时必为 dict。
- `apply.py:212`：`doc["content"]` 前面已 `lst = doc.get("content")` 并 `lst.pop(idx)`。
- `memory_tools.py:29`：整个函数体被 `try/except (TypeError, ValueError, OSError, OverflowError)` 包住，参数声明 `object` 是刻意的。
- `source_evidence.py:427`：两个长度不同的 identity 元组分别进 `seen_attempts` / `seen_evidence` 两个集合，只是同一个变量名被复用。
- `tool.py:1862/1925`：上文 `1824` 行已 `artifact = tool_result.subagent_envelope if tool_result is not None else None`，artifact 非空 ⇒ tool_result 非空。
- `tool.py:1294`：`kind` 是 `Literal["expert","team"]`，`build_dispatch_scope` 只判 `== "team"`，传 `"expert"` 正确落入单专家分支——是**词汇表不统一**（expert/team vs agent/team），不是分支错误。

原因很清楚：这套代码在运行时做了大量防御（`getattr` 兜底、`isinstance` 前置、宽 `try/except`）。**这些防御正是 mypy 报错的来源**。

由此得出本方案最重要的一条约束：

> 清存量时，**不允许把"容错"改成"假设"**。为了让 mypy 闭嘴而把 `getattr(x, "f", None)` 换成 `x.f`、把宽 `except` 收窄，等于把今天的软失败改写成明天的硬崩溃——净负收益。

正确的改法是**让收窄可被静态证明**：`getattr(_e, "role", None) == "assistant"` → `isinstance(_e, MessageEntry) and _e.role == "assistant"`。既让类型检查生效，也让代码更直白，且不削弱容错。判断不了的就保留错误、留在 baseline 里，**基线允许长期持有少量顽固条目**。

## 4. 分批计划

顺序按**改动风险**排，不按错误数排。

| 批次 | 范围 | 条数 | 改法 | 风险 |
|---|---|---:|---|---|
| **0. 接线** | CI 加 job + 冻结基线 | 115→115 | 见 §5 | 零（不动代码） |
| **1. 纯注解** | 6 个目录的 `no-untyped-def` / `type-arg` / `var-annotated` / `no-any-return` | 33 | 补函数签名、补泛型参数 | 低，零行为变更 |
| **2. 小面积判断** | `app/web` 4 + `engine/document` 4 + `infra` 1 | 9 | 逐条读代码 | 低 |
| **3. 第三方 stub** | `engine/toolkit` 7 + `experts` 2 + `runtime` 2 + `infra/config` 2 | 13 | 补 stub 或 `# type: ignore[code]` 并写明理由 | 低–中 |
| **4. 子代理域** | `engine/subagent` 28（`tool.py` 占 16） | 28 | 多为 `isinstance` 收窄替代 `getattr`；`kind` 词汇表统一 | 中，需评审 |
| **5. 执行域** | `engine/execution` 32 | 32 | 变量复用不同元组形状、union 合并需改数据结构定义 | **中高，逐条评审** |

合计 33 + 9 + 13 + 28 + 32 = 115，与 §3 的实测一致。

每批完成后的固定动作：

1. `python scripts/check-types.py --update`（基线收缩，只能变小）
2. 全量 `pytest tests -q` 必须绿
3. 提交信息里写清"本批消了哪几条、哪些是改写法、哪些是补注解"，便于事后回看有没有"为消错而牺牲容错"

批次 1 可以一次做完（31 条纯机械）。批次 4、5 建议按文件拆成多次提交，单次不超过 10 条，便于 review 和回滚。

## 5. CI 接线

加到 `.github/workflows/tests.yml`（与现有 job 同风格）：

```yaml
  # 类型闸门：只拦新增 mypy 错误。存量由 backend/mypy-baseline.txt 冻结，
  # 清完一批用 `python scripts/check-types.py --update` 收缩。
  # 版本必须 pin：mypy 小版本会改变推断结果，浮动版本会让基线无故漂移。
  backend-types:
    runs-on: ubuntu-latest
    defaults:
      run:
        working-directory: backend
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
          cache: pip
      - name: Install backend and type-check deps
        run: |
          pip install -e ".[postgres,test]"
          pip install "mypy==2.1.0" "types-PyYAML>=6.0.12" "types-croniter>=6.0"
      - name: Type gate (new errors only)
        run: python ../scripts/check-types.py
```

要点：

- **`mypy` 必须 pin 到具体版本**（`==2.1.0`）。`pyproject.toml` 里现在是 `mypy>=2.1.0`，浮动版本一旦变更推断规则，基线会整体失真——这不是理论风险，mypy 每次 minor 都会改推断。建议把 `dev` extra 里的 `mypy>=2.1.0` 同时改成 `mypy==2.1.0`。
- 装 `[postgres,test]` 是为了让 `asyncpg` / `pytest` 的符号可解析；缺依赖会产生假的 `import-untyped`。
- 脚本内部自己 `cd backend`，从哪个目录调用都可以。

## 6. 终点

基线清空 → 把 CI 那步换成直接 `python -m mypy src/prismclaw`（保留 pin），删除 `backend/mypy-baseline.txt` 与 `scripts/check-types.py` 的 `--update` 分支。闸门从"只拦新增"升级为"全量必须干净"，这才是最终形态。

## 7. 不做的事

- **不为了清零而改运行时行为**（见 §3 的约束）。
- **不引入 `mypy-baseline` 等外部工具**：本项目 CI 已有"自己写闸门脚本"的风格（`gen-mcp-services.py --check`、几条 grep 边界），多一个依赖不值得。
- **不对 `tests/` 跑类型检查**：测试里大量 `SimpleNamespace` 与假对象，strict 化收益低、噪音高。
- **不把 `strict` 拆成 per-module 白名单**：`[[tool.mypy.overrides]]` 的 per-module `strict` 在混合模式下有已知的推断差异，且会让"哪些目录已达标"分散在配置里；baseline 单文件更直观、可审计。
