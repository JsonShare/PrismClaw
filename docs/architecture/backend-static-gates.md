# 后端静态质量闸门

后端 CI 对 `src` 执行 mypy strict，对 `src + tests` 执行 Ruff lint 与格式检查。
所有闸门直接检查最新代码，不使用存量 baseline 或差异豁免。

## 1. CI 任务与命令

工作流：`.github/workflows/tests.yml`。

| Job | 本地命令（`backend/` 下） | 范围 |
|---|---|---|
| `backend-types` | `python -m mypy src/prismclaw` | `src/prismclaw`，strict |
| `backend-lint` | `python -m ruff check src tests --select E,F,I,UP,B` | `src` 与 `tests` |
| `backend-lint` | `python -m ruff format --check src tests` | `src` 与 `tests` |

类型与 lint 任务安装 `pyproject.toml` 的 `dev` extra；类型任务同时安装 `postgres`
extra，使 asyncpg 等依赖的符号可解析。

本地使用项目规定的 conda `pyclaw` 环境时，可在仓库根目录执行：

```bash
conda run -n pyclaw sh -c 'cd backend && python -m mypy src/prismclaw'
conda run -n pyclaw sh -c 'cd backend && python -m ruff check src tests --select E,F,I,UP,B'
conda run -n pyclaw sh -c 'cd backend && python -m ruff format --check src tests'
```

## 2. mypy：全量 strict

`[tool.mypy]` 设置：

```toml
python_version = "3.12"
strict = true
plugins = ["pydantic.mypy"]
```

检查范围只有 `src/prismclaw`，不对 `tests/` 做 strict 检查。测试中的假对象、
`SimpleNamespace` 和动态替身不适用同一套类型约束。

第三方库缺少类型信息时，在 `[[tool.mypy.overrides]]` 中按模块设置
`ignore_missing_imports`。不为消除导入警告在源码树中维护本地类型桩，也不设置
per-module strict 白名单或 baseline。

类型收紧应修正真实契约：补齐 Protocol 成员、收窄可空值、明确请求依赖对象。
不能为了让检查通过而把运行期容错改成未经验证的属性假设，也不能用 `cast` 掩盖
调用链中的形状不一致。确需豁免时，使用带理由的窄范围 `# type: ignore[code]`。

## 3. Ruff lint：显式规则集

强制规则为：

| 规则组 | 检查内容 |
|---|---|
| `E` | pycodestyle 错误 |
| `F` | Pyflakes，包括未使用导入、未定义名称 |
| `I` | import 排序 |
| `UP` | Python 语法与标准库现代化 |
| `B` | 常见缺陷与易错写法 |

命令显式 `--select E,F,I,UP,B`，不使用 `pyproject.toml` 中面向全量检查的
`select = ["E", "F", "I", "N", "UP", "ANN", "ASYNC", "B", "SIM"]` 作为 CI 规则集。

未纳入强制范围的主要规则有明确的边界：

- `N815`：HTTP/JSON 字段使用 camelCase 是外部契约，不能统一改成 snake_case；
- `ANN401`：插件协议、JSON payload 和运行时边界存在有意的 `Any`；
- `ASYNC240`：async 函数中的阻塞文件调用涉及执行模型调整，不能只做机械替换；
- 其余 `SIM`、`N803` 等属于可选的风格改进，尚未进入强制范围。

lint 同时覆盖 `src` 与 `tests`。`tests` 侧的存量（格式化后 78 处：`E501` 63、
`I001` 8、`E402` 6、`UP035` 1）已清零后接入，修法不含任何 `# noqa`：`I001`/`UP035`
用 `--fix`，`E402` 是把夹在 import 块中间的 helper 移到块后，`E501` 拆成隐式拼接
（断点选词/句边界，拆完用「相邻字符串常量折叠后比 `ast.dump`」验证内容未变）。

`ANN` 组仍不在强制范围：`tests` 侧 `ANN201/001/202` 合计 2057 处（缺函数返回/参数
注解）是夹具的固有形态，不是缺陷。这与类型闸门"不对 `tests` 跑 strict"同一判断——
被排除的是**规则组**，不是路径。

## 4. Ruff format：`src + tests`

格式检查命令：

```bash
python -m ruff format --check src tests
```

格式统一覆盖生产代码和测试代码。需要修复时执行：

```bash
python -m ruff format src tests
```

`.prismclaw` 按 Ruff `exclude` 配置不参与格式化。生成物的模板必须直接产出符合
formatter 的形状；文档样式等生成物仍由各自的 `--check` 校验，不能通过排除格式化
长期保留两种排版。

唯一例外是 `[tool.ruff].exclude` 里的域 manifest（`src/subpackages/*/_manifest_generated.py`、
`src/prismclaw_*/_manifest_generated.py`）：它由 Node 脚本 `scripts/compile/domains-registry.mjs`
生成、且被 `.gitignore` 排除，既不在 review 里出现也没人手写。而且强制的 `E501` 是行宽规则，
生成器里的 `MenuEntry(key=..., label=<中文>)` 天然超宽——要在这一侧合规，就得让 Node 复刻
Ruff 的宽字符计宽与折行规则，那是第二个事实源。所以生成物整体不进检查（check 与 format
都不看），模板侧则必须直接产出合规形状（见上一段）。

## 5. 工具版本精确固定

`backend/pyproject.toml` 的 `dev` extra 固定：

```text
mypy==2.1.0
ruff==0.15.14
```

mypy 小版本可能改变推断规则，Ruff 小版本可能增加或调整规则及格式化结果。
lint 与 format 必须使用同一个精确版本；升级工具版本应作为独立变更，并同步处理
新规则和格式化差异。

## 6. 上下文预算的附加守门

`backend-context-budget` job 除运行预算、配置和压缩相关测试外，还检查已删除的
预算配置路径不会被重新引用：

```bash
! grep -rnE 'context\.budget\.|budget\.(window_tokens|system_zone_tokens|dynamic_zone_tokens|output_reserve_tokens|subcaps)' \
    src/prismclaw --include='*.py'
```

预算字段和配置边界见 [上下文窗口与预算架构](context-window-budget.md)。
