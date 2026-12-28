# personal 业务域 · 服务端

## 职责

**当前没有业务职责。** 本包只做一件事：让核心发现个人域并输出菜单清单。

公众号写作属于「纯前端 + 核心工作区」的组合：一篇文章 = 一个核心工作区
（`article-<8hex>`），正文 `article.md`、元数据信封 `workbench-data.json` 与图片 `images/`
全部落在工作区文件里，由前端经核心 `/api/workspaces`、`/api/workbench-meta` 与 `/api/files/*` 读写，
域后端不参与，也不保存任何业务数据。

| 层 | 现状 |
|---|---|
| `integration/bundle.py` | 三阶段全部空实现（`on_build_runtime` 只 `ctx.commit()`） |
| `api/` `services/` `persistence/` `domain/` `deploy/sql/` | 尚未创建，等有域自有数据时再按范本加 |
| 数据表 | 无 |

空实现是有意的，不是占位：域不注册工具 / 钩子 / 技能，是因为业务域不持有
专家人格与技能正文（`docs/architecture/biz_domain/domain-bundle-design.md`）；
不注册路由，是因为公众号写作全程不走域后端。

## 为什么还要有 Bundle

删掉它前端也能跑——条件是**后端一个域都没返回**（`discoverAndRegisterDomains`
的降级路径会全量本地注册）。一旦仓库里出现第二个域，`GET /api/domains/manifests`
非空，个人域就会静默消失。Bundle 存在的唯一理由是让本域出现在那份清单里。

## 菜单

菜单来自 `scripts/compile/domains.yaml`，编译后写入 `_manifest_generated.py`
（该文件被 `.gitignore` 排除，干净检出时不存在，需先跑编译）。
**不要在这里手写第二份菜单。**

| key | label | group | 图标 | 模式 |
|---|---|---|---|---|
| `writing` | 公众号写作 | 个人创作 | `assets/icons/writing.svg`（`icon: pen-line`） | 菜单平铺到系统侧栏（一行「图标 + 公众号写作」），点它全屏渲染功能页，无域内二级菜单 |

## 安装

```bash
node scripts/compile/domains-registry.mjs
pip install -e backend/src/subpackages/personal
```

`pyproject.toml` 用 `bypass-selection = true` 只产 dist-info：运行期代码一律从
`backend/src/subpackages/personal/` 导入（PYTHONPATH 已含 `backend/src`），
site-packages 里那份永远不会被 import。
