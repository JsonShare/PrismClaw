# legal 业务域 · 服务端

## 职责

本包提供法律知识库的域内检索 API 与案件看板（多案件 + 一案一工作区办理）的业务
API，并让核心发现法律域、输出菜单清单。案件看板的域功能说明见
[`05-案件看板.md`](../../../../frontend/subpackages/legal/docs/05-案件看板.md)。

文书起草与合同审查属于「前端收集 + 核心会话」的组合：页面把用户输入组装成文本，
经 `frontend/src/domains/handoff.ts` 交给核心新建会话，并按
`frontend/subpackages/legal/src/data/expert.ts` 或 `contractReviewExpert.ts`
选择专家及可选的 `owner:skill`。当前默认文书专家是 `legal-document`；家事、劳动、
合同交易、常见民事和批准的商事案由使用各自的领域专家，合同审查另按公司股权／
并购事项分流。完整路由以这两个数据文件和 `frontend/tests/legal-expert-routing.test.mjs`
为准，不在本 README 复制易过期的逐类映射。

因此：

| 层 | 现状 |
|---|---|
| `integration/bundle.py` | 基础设施阶段不注册 store；运行时阶段不注册工具 / 钩子 / 技能，但必须 `ctx.commit()`；生命周期阶段注册知识库与案件看板路由并提供域清单 |
| `api/` `services/` `domain/` | 已创建：分别承载知识库与案件看板 HTTP 接口、检索任务与 MCP 调用、语料分类和案件等领域定义 |
| `persistence/` `deploy/sql/` | 尚未创建；当前没有需要落库的域自有数据 |
| 数据表 | 无 |

不注册工具 / 钩子 / 技能是有意的：业务域不持有专家人格与技能正文
（`docs/architecture/biz_domain/domain-bundle-design.md`）。知识库路由则必须
由本域注册，因为核心不提供通用的 MCP 调用端点；文书起草与合同审查的 handoff
不经过这些路由。

## 为什么还要有 Bundle

Bundle 有两个实际职责：注册 `/api/legal/kb/*` 知识库路由与 `/api/legal/case/*`
案件看板路由，以及让本域出现在
`GET /api/domains/manifests` 中。删掉它不仅会丢失知识库接口；一旦后端返回了
其他域的清单，法律域还可能从 `discoverAndRegisterDomains` 的注册结果中消失。

## 菜单

菜单来自 `scripts/compile/domains.yaml`，编译后写入 `_manifest_generated.py`
（该文件被 `.gitignore` 排除，干净检出时不存在，需先跑编译）。
下表只是当前快照；增删菜单只能改 `domains.yaml`，不要以本表为配置源。

| key | label | group | 图标 | 模式 |
|---|---|---|---|---|
| `draft` | 文书起草 | 法律业务 | `assets/icons/draft.svg`（`icon: file-text`） | 菜单平铺到系统侧栏，点击全屏渲染对应功能页，无域内二级菜单 |
| `contract_review` | 合同审查 | 法律业务 | `assets/icons/contract-review.svg`（`icon: file-search`） | 同上 |
| `tools` | 常用工具 | 法律业务 | `assets/icons/tools.svg`（`icon: calculator`） | 同上 |
| `knowledge` | 法律知识库 | 法律业务 | `assets/icons/knowledge.svg`（`icon: book-open`） | 同上 |
| `case` | 案件看板 | 法律业务 | `assets/icons/case.svg`（`icon: briefcase`） | 同上 |

## 安装

```bash
node scripts/compile/domains-registry.mjs
pip install -e backend/src/subpackages/legal
```

`pyproject.toml` 用 `bypass-selection = true` 只产 dist-info：运行期代码一律从
`backend/src/subpackages/legal/` 导入（PYTHONPATH 已含 `backend/src`），
site-packages 里那份永远不会被 import。

## 扩展

新增需要域自有持久化的数据能力时，再按
`docs/architecture/biz_domain/domain-package-template.md` 增加
`persistence/`、`deploy/sql/` 及对应迁移；新增页面菜单则修改
`domains.yaml` 并重新编译，侧栏会在同一 group 下生成入口，不需要改核心代码。
