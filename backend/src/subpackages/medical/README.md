# medical 业务域 · 服务端

## 职责

**当前没有业务职责。** 本包只做一件事：让核心发现医疗域并输出菜单清单。

医学翻译与智能病历都属于「前端收集 + 核心会话」的组合：页面把用户选定的语言方向
（仅翻译页）、原文/病例资料与交付要求组装成一段纯文本，经
`frontend/src/domains/handoff.ts` 交给核心会话，由核心会话完成实际工作：

| 页面 | 专家 | 技能 |
|---|---|---|
| 医学翻译 | `translation-med` | `translation-med:medical-translation` |
| 智能病历 | `record-med` | `record-med:panoramic-record-html` |

因此：

| 层 | 现状 |
|---|---|
| `integration/bundle.py` | 三阶段全部空实现（`on_build_runtime` 只 `ctx.commit()`） |
| `api/` `services/` `persistence/` `domain/` `deploy/sql/` | 尚未创建，等有域自有数据时再按范本加 |
| 数据表 | 无 |

空实现是有意的，不是占位：域不注册工具 / 钩子 / 技能，是因为业务域不持有
专家人格与技能正文（`docs/architecture/biz_domain/domain-bundle-design.md`）；
不注册路由，是因为翻译页全程不走域后端。

## 为什么还要有 Bundle

删掉它前端也能跑——条件是**后端一个域都没返回**（`discoverAndRegisterDomains`
的降级路径会全量本地注册）。一旦仓库里出现第二个域，`GET /api/domains/manifests`
非空，医疗域就会静默消失。Bundle 存在的唯一理由是让本域出现在那份清单里。

## 菜单

菜单来自 `scripts/compile/domains.yaml`，编译后写入 `_manifest_generated.py`
（该文件被 `.gitignore` 排除，干净检出时不存在，需先跑编译）。
**不要在这里手写第二份菜单。**

| key | label | group | 图标 | 模式 |
|---|---|---|---|---|
| `translate` | 医学翻译 | 临床业务 | `assets/icons/translate.svg`（`icon: languages`） | 菜单平铺到系统侧栏（一行「图标 + 医学翻译」），点它全屏渲染功能页，无域内二级菜单 |
| `record` | 智能病历 | 临床业务 | `assets/icons/record.svg`（`icon: file-heart`） | 同上；产出物是技能生成的单页 HTML，经 `present_files` 进右侧交付物面板 |

## 安装

```bash
node scripts/compile/domains-registry.mjs
pip install -e backend/src/subpackages/medical
```

`pyproject.toml` 用 `bypass-selection = true` 只产 dist-info：运行期代码一律从
`backend/src/subpackages/medical/` 导入（PYTHONPATH 已含 `backend/src`），
site-packages 里那份永远不会被 import。

## 后续

加入「医学知识库」等需要域自有数据的能力时，按
`docs/architecture/biz_domain/domain-package-template.md` 增加
`api/ services/ persistence/ domain/ deploy/sql/`；那时 `domains.yaml` 再加一条菜单，
侧栏自动在同一 group 下多出一行（不需要改核心代码）。
