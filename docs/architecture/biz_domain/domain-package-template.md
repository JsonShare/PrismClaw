# 业务域分包标准范本（demo）

> 适用：`backend/src/subpackages/<domain>` 与 `frontend/subpackages/<domain>`。
> 本文以 `demo` 为占位域名，给出目录结构、分层契约与实现规范；新增业务域时整体复制本范本，只替换域名与业务内容。现有落地实现只覆盖前端分包与后端装配层，`api/ services/ persistence/ domain/ deploy/sql/` 五层仍为空——涉及后端分层的部分以本范本为唯一依据。
>
> 上位规范：[业务域功能架构规范](./domain-bundle-design.md)。范本只解决“怎么组织代码”，不改变“业务域不含独立 Agent / 专家 / 技能 / 插件”的定位。

---

## 一、范本边界

### 可直接建设

页面、业务 API、业务服务、业务规则、业务数据与持久化、域菜单声明、工作台装配。

### 不得出现在域包内

`agents/`、`experts/`、`skills/`、`commands/`、`plugins/`、`.plugin/`、`mcp.json`、独立模型配置、独立 Agent Loop、与核心并行的会话或任务状态存储。

### 保留的核心骨架

域包之外的 `DomainBundle` 协议、`DomainRegistry`、`/api/domains/manifests`、`frontend/src/domains/registry.ts`、`DomainSection` 属于核心，不得复制进域包。

---

## 二、目录结构

### 2.1 后端

```text
backend/src/subpackages/demo/
├── pyproject.toml              # 独立可安装包 + entry point 注册
├── README.md                   # 域职责、菜单、数据表、接口清单
├── __init__.py                 # 包说明，不含逻辑
├── _manifest_generated.py      # 编译产物，禁止手改
│
├── integration/                # 唯一与核心装配打交道的层
│   ├── __init__.py
│   └── bundle.py               # DemoBundle：三阶段注册 + get_manifest
│
├── api/                        # HTTP 层
│   ├── __init__.py
│   ├── deps.py                 # Store / 服务依赖获取
│   └── items.py                # 业务路由（按资源分文件）
│
├── models/                     # 请求 / 响应 / 视图模型
│   ├── __init__.py
│   ├── schemas.py              # 入参与校验
│   └── view_models.py          # 出参组装（camelCase 直出）
│
├── services/                   # 业务编排
│   ├── __init__.py
│   └── item_service.py         # 事务边界、状态流转、核心任务组装与结果校验
│
├── domain/                     # 纯业务规则，无 IO
│   ├── __init__.py
│   ├── enums.py                # 状态、类型枚举
│   └── rules.py                # 状态机、校验函数
│
├── persistence/                # 数据访问
│   ├── __init__.py
│   ├── store.py                # DemoStore
│   └── helpers.py              # get_demo_store / row_to_dict
│
└── deploy/
    └── sql/
        └── 001_init.sql        # 业务表 DDL，启动时自动扫描执行
```

### 2.2 前端

```text
frontend/subpackages/demo/
├── WorkbenchPage.tsx           # 唯一入口，必须位于分包根目录（文件名与导出名固定为 WorkbenchPage）
├── src/
│   ├── app/
│   │   └── DemoWorkbenchApp.tsx    # 页切换 + URL 同步 + 侧栏回报
│   ├── pages/
│   │   ├── OverviewPage.tsx
│   │   └── DetailPage.tsx
│   ├── components/                 # 域内私有组件
│   ├── api/
│   │   ├── client.ts               # 统一请求封装（token、错误归一）
│   │   └── demo.ts                 # 业务接口函数
│   ├── types/
│   │   └── index.ts                # 与后端 view model 对齐的类型
│   └── styles/
│       ├── demo.css                # 结构与令牌转发
│       ├── light.css               # [data-theme=light] 取值
│       └── dark.css                # [data-theme=dark] 取值
└── assets/
    └── icons/                      # 侧栏图标（构建期哈希）
```

可选文件（有就生效，不需要改 domains.yaml）：

| 文件 | 作用 |
|---|---|
| `frontend/subpackages/<domain>/recommended-queries.json` | 首页空态「试一试」的域内案例，结构 `{ "groups": [{ "title", "items": [{ "title", "prompt", "expertId?" }] }] }`。`items` 可带可选 `expertId`（值为已注册的专家包名）：用户点击该条时核心会经 `useExpertSelection` 自动选中对应专家（无会话写草稿态、有会话串行写服务端），未选专家时作用域为 `none`、专家包技能对模型不可见。编译期由 `domains-registry.mjs` 注入 `DOMAIN_SUGGESTIONS_MAP`；缺失时该域回落核心默认池 `frontend/src/data/defaultSuggestions.json`。 |

前端不放 `node_modules` 之外的构建配置、不放独立路由库、不放全局主题覆盖。

---

## 三、装配契约

### 3.1 域名与入口

| 位置 | 键 | 值 |
|---|---|---|
| `scripts/compile/domains.yaml` | 域名 | `demo` |
| `pyproject.toml` entry point | `demo` | `subpackages.demo.integration.bundle:DemoBundle` |
| 前端入口（约定推导） | 文件 | `subpackages/demo/WorkbenchPage.tsx` |
| 前端入口（约定推导） | 导出名 | `WorkbenchPage` |

域名在三处必须一致。前端入口**不在 `domains.yaml` 声明**：所有域的文件名与导出名完全相同（都是 `WorkbenchPage`），只有分包目录不同，编译器按约定推导并在编译期校验文件存在，缺失即报错。

### 3.2 domains.yaml 条目

```yaml
  demo:
    enabled: false            # 范本默认不参与构建
    label: 演示工作台
    backend_path: backend/src/subpackages/demo
    frontend_path: subpackages/demo
    menus:
      - key: overview
        label: 概览
        group: 演示
        icon_asset: assets/icons/overview.svg
      - key: detail
        label: 明细
        group: 演示
        icon_asset: assets/icons/detail.svg
```

菜单的标签、顺序、分组只在此声明。禁止在 `_manifest_generated.py` 或前端手写第二份菜单。

### 3.3 编译与安装链路

```text
domains.yaml
  └─ node scripts/compile/domains-registry.mjs
       ├─ frontend/src/domains/_lazy_map.generated.ts   # 懒加载映射 + 导航项
       ├─ backend/src/subpackages/demo/_manifest_generated.py
       └─ scripts/compile/out/.domains.env              # PRISMCLAW_BACKEND_PATHS
  └─ pip install -e backend/src/subpackages/demo        # 仅启用的域
  └─ pnpm run build（frontend，包管理器为 pnpm）
```

被裁剪（`enabled: false`）的域不生成前端映射；若后端仍返回该域 manifest，前端会跳过注册，不报错也不白屏。

**域包的 wheel 只承载 entry point，不承载代码。** 运行期域代码一律从
`backend/src/subpackages/<域>/` 导入（`PYTHONPATH` 已包含 `backend/src`），
site-packages 里那份永远不会被 import。因此 `pyproject.toml` 用
`bypass-selection = true` 只产 dist-info：

```toml
[tool.hatch.build.targets.wheel]
bypass-selection = true   # 只注册 entry point，不打包 .py
```

两种看似正常的写法都有实测缺陷，不要用：

| 写法 | 后果 |
|---|---|
| `packages = ["."]` | 把 `api/` `config/` `services/` `tools/` 等**通用名字**平铺进 site-packages 根。裸 `import tools` 会命中域内部模块，抛 `attempted relative import beyond top-level package` |
| `packages = ["subpackages/<domain>"]`（误写实际域名以外的路径） | hatch 相对项目根（即域目录）解析，找不到该路径，产出**空 wheel**，entry point 缺失 |

`_manifest_generated.py` 由编译器生成且被 `.gitignore` 排除，干净检出时
宿主机没有该文件。Docker 构建需在 `COPY backend/src/` **之后**显式从
Stage 1 复制一次 `subpackages/`，否则运行期 `get_manifest()` 抛
`ModuleNotFoundError`。

---

## 四、后端分层契约

### 4.1 依赖方向

```text
api ──► services ──► domain
 │          │
 │          └──────► persistence ──► schema
 └────────────────────────────────────┘（只读 Store 接口）

integration ──► 以上全部（仅装配，不含业务逻辑）
```

硬性规则：

1. `domain/` 不导入 FastAPI、SQLAlchemy、`persistence`、`api`、`services`；只放纯函数与枚举。
2. `persistence/` 不导入 `api`、`services`；只做 SQL 与行映射。
3. `services/` 可调 `domain` 与 `persistence`，对核心只走下方 import 白名单。
4. `api/` 只做鉴权、参数校验、调用服务、组装响应；不写 SQL、不写业务判断分支。
5. `integration/bundle.py` 只做注册与接线，不实现业务。

对核心的 import 白名单（import-linter c3 强制，零豁免）：

| 允许 | 说明 |
|---|---|
| `prismclaw.schema` | 契约层：Protocol + 数据类型 + 配置 |
| `prismclaw.infra` | 支撑包：连接/路径/日志/安全 |

- 禁止 `prismclaw.app`、`prismclaw.assembly`、`prismclaw.runtime`、`prismclaw.engine` 以及其他域（`subpackages.*` 互引）。
- **鉴权不走域侧 import**：`_lifespan` 调用 `auth.mount_domain_routers()` 统一挂载并注入 `get_domain_user`，验签后把 `user_id` 写入 `request.state`；域端点经 `api/deps.py` 的 `current_user_id` 只读该值（见 §4.1.1）。测试也复用 `mount_domain_routers`，不要手工复制鉴权依赖。

#### 4.1.1 域端点如何取当前用户

```python
# api/deps.py —— 域自持的读取依赖（不 import 任何 auth 模块）
def current_user_id(request: Request) -> str:
    user_id = getattr(request.state, "user_id", None)
    if not isinstance(user_id, str) or not user_id:
        raise HTTPException(status_code=401, detail="Missing bearer token")
    return user_id

# 端点签名
async def get_case(case_id: str, user_id: str = Depends(current_user_id)) -> ...
```

- fail-closed：`request.state` 无 `user_id`（未经核心挂载链路）一律 401。
- 无需逐端点声明登录的路由，可在 `APIRouter(..., dependencies=[Depends(current_user_id)])` 上统一挂。

### 4.2 Bundle 骨架

```python
class DemoBundle:
    name = "demo"
    required_core_version = ">=0.1.0,<2.0.0"
    depends_on: list[str] = []
    task_store: Any | None = None

    async def on_build_infrastructure(self, ctx: DomainInfrastructureContext) -> None:
        from ..persistence.schema import ensure_demo_schema
        from ..persistence.store import DemoStore

        ctx.register_store("demo", DemoStore(ctx.db_engine))
        await ensure_demo_schema(ctx.db_engine)

    def on_build_runtime(self, ctx: DomainRuntimeContext) -> None:
        # 目标形态不注册域工具 / 域技能 / 域钩子
        ctx.commit()

    def on_build_lifecycle(self, ctx: DomainLifecycleContext) -> None:
        # items_router = APIRouter(prefix="/demo/items", ...)
        from ..api.items import router as items_router

        # 域路由直接挂在 app 上：/api 是应用级前缀，/demo/items 是 router 前缀。
        ctx.register_route(items_router, prefix="/api")

    def get_manifest(self) -> DomainManifest:
        from .._manifest_generated import MANIFEST

        return MANIFEST
```

要点：

- `on_build_infrastructure` 可以是 `async`，其余同步。
- `on_build_runtime` 必须调用 `ctx.commit()`，即使没有注册内容。
- Store 通过 `ctx.register_store(name, store)` 暴露，路由用 `AppState.get_domain_store` 取回，不建立模块级全局单例。
- `get_manifest` 只读编译产物，不手写菜单。

### 4.3 路由与依赖

```python
router = APIRouter(prefix="/demo/items", tags=["demo"])

@router.get("")
async def list_items(
    request: Request,
    store: DemoStore = Depends(get_demo_store),
) -> dict[str, Any]:
    ...
```

- 域前缀（如 `/demo/items`、legal 的 `/legal/kb`）归 `APIRouter`；`register_route(router, prefix="/api")` 只补应用级 `/api`，最终路径为 `/api/demo/items`，不要在两层重复前缀。
- `deps.py` 统一提供 `get_demo_store`，签名即文档。
- 出参直接返回 camelCase 视图模型，前端不做字段搬运。

### 4.4 服务与状态流转

- 事务边界在 `services/`，一服务方法一次业务动作。
- 状态流转必须经 `domain/rules.py` 的显式函数校验，不在路由里写 `if status == ...`。
- 写操作记录 `created_by` / `updated_by`，关键动作写操作日志。
- 需要幂等的写接口接收 `client_request_id`，重复请求返回同一结果。

### 4.5 智能动作接入

```text
api（校验业务对象与参数）
  → services（组装最小上下文 + 输出契约）
  → 核心公开会话 / 任务应用服务（默认核心 Agent，按需 expert_id）
  → 返回结果或产出物引用
  → services 按 Schema 校验
  → persistence 写入业务结果
  → api 返回业务视图
```

- 业务服务只保存 `session_id` / `task_id` 关联，不复制核心运行状态。
- 模型输出未经校验不得落库。
- 执行者选择以 `expert_id` 表达，域包不保存专家人格或技能正文。

---

### 4.6 SQL 自建脚本

业务表 DDL 属于域自有资产，随域包存放；仓库根下已无 SQL 目录，核心表结构随核心包内置于
`backend/src/prismclaw/deploy/sql/001_core.sql`（应用启动时执行），扩展由 `deploy/postgres/extensions.sql`
在 initdb 时空卷创建。

| 项目 | 规范 |
|---|---|
| 位置 | `backend/src/subpackages/<domain>/deploy/sql/` |
| 命名 | `<3 位序号>_<描述>.sql`，如 `001_init.sql`；按文件名升序执行 |
| 触发 | 系统启动装配域后自动扫描，Bundle 不写任何 schema 调用 |
| 幂等 | 语句使用 `IF NOT EXISTS`；每个文件独立持有 advisory lock |
| 失败 | 记入 `/api/domains/status`，不阻断服务启动 |
| 无表 | 没有 `deploy/sql` 目录视为无业务表，正常跳过且不报错 |

约束：

- 域包不得自带 SQL 执行器、迁移框架或版本表；扫描与执行由核心 `apply_domain_sql` 统一实现。
- 表名、索引名仍按 `<pc_<domain>_*>` 命名；SQL 文件只描述结构，不写入业务数据。
- 变更已有脚本仅限未上线阶段；上线后新增改动一律追加新序号脚本，不改历史文件。

### 4.7 工作台元数据（`workbench-data.json` 信封约定）

业务工作台的元数据放**工作区根 `workbench-data.json`**（跨域通用信封约定文件名；核心常量 `WORKBENCH_META_FILENAME`、判定谓词 `is_workbench_meta_rel` 在 `prismclaw/infra/workspace_paths.py`），不写核心 `workspaces.json`（核心只存 `name/created_at_ms/sandbox_tier`，不感知业务域）。

文件采用**通用信封 + 域私有载荷**，信封字段跨业务工作台统一（核心模型 `WorkbenchEnvelope`、校验 `validate_envelope`、迁移 `migrate_envelope`、读写 `load_envelope` / `write_envelope_atomic` / `scan_envelopes` / `workbench_write_lock` 分别在 `prismclaw/schema/content/workbench.py` 与 `prismclaw/infra/workbench_store.py`）：

| 字段 | 说明 |
|---|---|
| `schemaVersion` | 信封版本（通用约定，当前 `1`；必须为整数） |
| `id` | 工作台实例 id（= workspace id） |
| `domain` | 所属业务域（`^[a-z][a-z0-9_]*$`）；**一个工作区只属于一个业务域**，首次写入即绑定，不允许两域共用、不可改 |
| `name` | 展示名（业务侧名字权威，与核心工作区展示名允许不一致；strip 非空、≤200、无控制字符 `Cc`，允许任意可打印字符） |
| `status` | 通用生命周期，仅 `active` / `archived`；域内子状态放 `data` |
| `owner` / `createdAt` / `updatedAt` / `archivedAt` | 归属与时间戳（`updatedAt` 由服务端刷新；`createdAt` 不可变，空时继承已有值） |
| `data` | 域私有载荷：schema 由所属域定义，其他域与核心不解析；含独立 `data.schemaVersion`（若存在必须为整数），与信封版本各自演进（`data` 迁移归各域） |

- **版本演进**：读到**未知更高版本**的条目保留、只读展示 + "请升级客户端"提示，不得隐藏（隐藏 = 业务对象凭空消失）；信封迁移归本通用约定（`migrate_envelope` 注册表链式升级，写时总是写当前信封版本）；核心读 `data.schemaVersion` 做版本比较，拒绝降级写入（`ENVELOPE_DATA_VERSION_CONFLICT`）。
- **写入**：纯前端域经核心受控通道 `PUT /api/workspaces/{id}/workbench-meta`（核心校验信封字段、不解析 `data`，`data` 序列化上限默认 256KB 可按域在 `domains.yaml` 的 `workbench_data_max_bytes` 覆盖）；有后端域可直写文件系统，但必须复用核心 `validate_envelope` / `workbench_write_lock` / `write_envelope_atomic` / `scan_envelopes`，不重复实现信封锁与原子写。域可在核心校验原语之上保留**域级降级 / 强类型解析**（如 legal 的 `degrade_corrupt_entries` 把 `data` 内损坏数组条目降级进 `data.corruptEntries`，再交给域 `CaseEnvelope.model_validate`；legal 不直接套用核心 `load_envelope` 的四态结果，而是自带 `_parse_envelope` 三阶段漏斗与 404 语义）。
- **域通道归属闸（零配置约定）**：核心 PUT 在 schema 校验前检查运行中应用的路由表是否存在 `/api/<domain>/*`——域 Bundle 按标准方式 `ctx.register_route(router, prefix="/api")` 挂载自有 REST 面（当前仅 legal：`/api/legal/case|kb`）即自动判定为后端深管，通用 `PUT` 返回 409 `ENVELOPE_DOMAIN_MANAGED`。无需在 `domains.yaml` 或 manifest 声明任何开关：新增后端域只要提供域 API 路由，通道归属自动成立；纯前端域（无域路由，如 personal / medical）自动放行。共享锁只防交错、不防通用浅校验通道用默认 `data` 全量覆盖域深管数据，故深管域只能走域 API（域后端仍复用核心锁 / 原子写 / 校验原语）；锁内还会按磁盘既有信封的 `raw.domain` 复查，防止 corrupt 托管信封被跨域重绑。
- `PUT` 校验矩阵：鉴权 401 → workspace_id 非法/保留名 400 → 目录不存在 404 → 请求体非 object 400 → `id != workspace_id` 400 → `domain` 非法 400 → 域通道关闭 409 `ENVELOPE_DOMAIN_MANAGED` → 信封 schema/体积 400 → 请求或已有信封 `schemaVersion` 更高 409 → 已有信封 `domain` 不同 409 → `data.schemaVersion` 降级 409 → `archived` 改回 `active` 409。错误响应 `{"detail": {"code": "ENVELOPE_*", "message": "..."}}`。
- **读取**：`GET /api/workspaces/{id}/workbench-meta` 返回 `{status, envelope, raw, error, errorCode, readOnly}`，`status` ∈ `ok` / `missing` / `corrupt` / `future`；`ok` 给迁移后 `envelope`（`raw=null`），`future` 给未迁移原始 `raw`（`envelope=null`、`readOnly=true`），`corrupt` 不崩溃、不隐藏、不回退旧文件；`future` 只读不迁移不覆盖。`GET /api/workbench-meta?domain=&status=&limit=&offset=&includeData=` 经 `scan_envelopes` 扫描全部工作区信封，返回 `{items, total, limit, offset}`，每条 `{id, domain, name, status, createdAt, updatedAt, archivedAt, data, corrupt, readOnly, error, errorCode}`，按解析后的 `updatedAt` 降序（并列 `id` 升序）；`includeData=false`（默认）时 `data` 只投影浅层标量。
- **保护（核心 G5 三道，仅限工作区根这一份）**：模型文件工具禁写根级该文件（读允许）；文件 API `delete`/`move`（src+dst）/`write_text`/`mkdir` 对根级该路径 400；`POST /api/files/upload_project` 落点同禁。子目录同名文件是普通用户文件，不受限。残余：bash 通道可删改该文件，属接受的边界，调用方读取时做 schema 校验兜底（损坏标"元数据损坏"不崩溃）。

## 五、前端实现与交互规范

### 5.1 入口文件

```tsx
import type { WorkbenchPageProps } from '@/domains/registry'

export function WorkbenchPage({ page, pageNonce }: WorkbenchPageProps) {
  return <DemoWorkbenchApp page={page} pageNonce={pageNonce} />
}

export default WorkbenchPage
```

- 文件必须保持在分包根目录，不可移入 `src/`。
- **文件名与导出名固定为 `WorkbenchPage`**，所有域一致，不加域名前缀。分包目录（`subpackages/demo/`）本身已表达域身份；写成 `DemoWorkbenchPage` 会让每个域的入口名各不相同，阅读与跨域对比都要多一层翻译。
- 该路径与导出名由编译器**按约定推导**，不需要也不允许在 `domains.yaml` 里用 `lazy_import` / `lazy_export` 重复声明。编译器会校验 `<分包>/WorkbenchPage.tsx` 存在，缺失即中断构建并给出明确错误，因此显式声明原本提供的「路径写错就报错」保障并未丢失。
- 样式只在入口导入一次，避免重复注入。
- **props 类型必须直接复用核心的 `WorkbenchPageProps`**（来自 `@/domains/registry`），域内不得另起同名副本。宿主只按这一份契约下发 `page` / `pageNonce`，域内复制一份只会两边漂移，且核心新增字段时各域收不到。

### 5.2 页切换与 URL

- 侧栏下发的 `page` 是唯一上行意图；`pageNonce` 自增表示“重复点击同一项”。
- **两个 props 都必须逐层透传**：`WorkbenchPage` → `DemoWorkbenchApp` → 页面组件。`pageNonce` 是「重置当前页」的唯一信号，只监听 `page` 会让重复点击被静默丢弃。入口层少解构一个字段，下游逻辑再完整也永不触发（编译期不报错，因为两个字段都是可选的）。
- 域内切页后调用 `reportDomainPage('demo', key)` 回报，供侧栏高亮。
- URL 统一写 `?domain=demo&page=<key>`，刷新与深链不丢当前页。
- 切换域时清理其他域的详情参数，避免被误读为有效详情 ID。

### 5.3 组件与样式

- 使用系统主题变量 `var(--c-*)`、字号 `var(--fs-*)` 与共享按钮、输入框、卡片；不新建全局主题。
- 域内样式按 `demo.css`（结构）+ `light.css` / `dark.css`（取值）三分组织。
- 图标使用 `lucide-react`，侧栏图标放 `assets/icons/` 由构建期哈希。
- 加载态、空态、错误态必须显式实现，不用通用 toast 掩盖业务失败。

### 5.4 数据访问

- 所有请求经 `api/client.ts`，统一附带 token、归一错误结构。
- 类型定义放 `types/index.ts`，与后端 view model 字段一一对应。
- 不在组件内直接 `fetch`，不硬编码 `/api/demo` 之外的地址。

### 5.5 依赖边界：分三档，别一刀切

| 档 | 允许 import | 说明 |
|---|---|---|
| ✅ **显式入口** | `@/domains/registry` 的 `WorkbenchPageProps`、`@/domains/nav-bus`、`@/domains/handoff`、`@/types/*`、`@/lib/system-adapter` 的 `{apiUrl, authedUrl, getAuthToken, getAuthUserId}`、`@/lib/workbenchEnvelope` 的 `WorkbenchEnvelope` / `EnvelopeLoadStatus` | 这些就是域与核心的契约面，放心用 |
| ✅ **纯叶子组件** | 零 store、零 context 的展示组件（如 `@/components/chat/MessageBubble`、`@/components/file/FileIcon`、`@/hooks/chat/useChatScroll`） | 只用它的 props / 返回值，不碰全局状态 |
| ⚠️ **存量豁免** | `@/components/chat/ChatInputBox` 这类**内部读写核心 store** 的组件 | 见下 |
| ❌ **禁止** | `@/stores/*`、`@/context/*`；直接读写核心的 `localStorage` 键（`prismclaw.auth` 等） | 都是"核心内部实现的形状"，改名即静默失效 |

- **核心 REST 接口清单（运行时 HTTP，非 import 契约）**：域前端经 `apiUrl` 调用的核心既有接口按"已登记即消费"管理，清单登记在 `domain-bundle-design.md` §8.5（当前登记：legal 案件看板消费的 workspaces / sessions / files 系列；personal 公众号写作消费的 workspaces / files 系列；跨域通用的工作台元数据信封 `GET/PUT /api/workspaces/{id}/workbench-meta` 与 `GET /api/workbench-meta`）。需要消费**新**核心接口时，先在 §8.5 登记再调用；接口语义变更以 `12-web-layer.md` 为准。

- **✅ 档是白名单**：需要新的域↔核心接触面时，先改这两张表（本表与 domain-bundle-design §8.5）再改码；表里没有的面一律先按 ❌ 对待。
- **域不引入登录状态/响应式身份**：身份只经 `@/lib/system-adapter` 快照门面读取（`getAuthUserId`，挂载时捕获一次），仅用于 localStorage key 隔离；身份变更经 login/logout → token 翻转 → 工作台整体重挂 → 域内快照值随之刷新（隐式重挂语义，守护条款——未来核心若引入不重挂的软切换须先改此条）。

核心存储键同样算契约外的东西。核心自己有三处硬编码（`App.tsx`、`context/AuthContext.tsx` 的 `AUTH_STORAGE_KEY`、`stores/tasks.ts`），域侧一律改走核心提供的 `{apiUrl, getAuthToken, getAuthUserId}` 门面（`lib/system-adapter.ts`，已实现），不再维护自己的 `api/client.ts`。

> 已登记偏离（2026-12-22）：`legal` 与 `personal` 两个域目前仍各自保留域内 `api/client.ts`（只做 `request<T>(path)` 封装，底层仍走 `apiUrl` + `getAuthToken` 门面），与上句口径不一致；待核心统一 API 客户端门面后再收敛。登记见 `domain-bundle-design.md` §8.5。

**为什么 ❌ 这一档是硬的**：`useUiStore.pendingComposerPrefill` 是核心内部结构，含目标会话、工作区、文件与自动发送等字段。域一旦直接写它，核心把字段改名、搬去别的 store、或加一个必填字段，域侧**不报错、只是不生效**——点了按钮没反应，也没有日志。类型系统只挡得住显式写入，`getState()` 松散赋值和 `as any` 都挡不住。

**⚠️ 这一档指的是什么**：`@/components/chat/ChatInputBox` 看起来是个输入框，其实内部**无条件**订阅核心 store（`activeConvId` / `expertStates[sessionKey]`），并把 `DRAFT_SESSION_KEY` 写死为字面量。域复用它，就隐式依赖了核心 store 的读接口和两个导出常量（`DRAFT_SESSION_KEY`、`EMPTY_EXPERT_STATE`）。

传 `abilitiesEnabled={false}` 只能关掉技能/专家入口（`:634`）和两个目录拉取 effect（`:206/225`），**写路径**确实不可达；但订阅还在——核心换会话会让域里的输入框跟着重渲染，核心改常量名会让域编译失败。

> 曾有域这样用，且因此付出过代价（域被移除后重开，才改为自写受控输入框），不再引入 `ChatInputBox`。

- **当前无域在用**，先视为待拆项，不急着动；
- **新增域不得再引入 `ChatInputBox`**。需要输入框就自己写一个受控组件，或等核心把它拆成"纯受控 InputBox + 外层容器"两半之后再复用；
- 任何域如果确实要复用一个非叶子组件，必须在域 README 里写明"它内部依赖了什么"，别让下一个人以为是纯展示件。

---

### 5.6 域 → 核心：交接通道（handoff）

**什么时候用**：域页面收集完内容，需要交给核心的会话/任务页继续执行。典型场景：页面填完表单 → 去新建任务页生成。

**怎么用**：只调 `@/domains/handoff`。

```ts
// frontend/src/domains/handoff.ts —— 核心拥有，与 nav-bus 同构（模块级状态 + 订阅）
export type HandoffCompletion =
  | { status: 'committed'; sessionId: string; workspaceId: string; title: string }
  | { status: 'failed'; reason: 'expert-unavailable' | 'skill-load-failed' | 'session-create-failed' }
  | { status: 'cancelled'; reason: 'superseded' | 'context-changed' }

export interface HandoffPayload {
  domainKey: string                 // 域名，用于日志与排错
  text: string                      // 域组装的任务描述；核心仅在有技能时前置技能卡片标记
  files?: File[]                    // 域已选好、尚未落盘的文件；核心负责上传
  workspaceId?: string              // 目标任务工作区；缺省 = 当前工作区
  expertId?: string | null          // 目标专家；显式 handoff 不可用时取消，不降级标准模式
  skillIds?: string[]               // 显式预选技能；全部必须可用，缺项取消而不过滤后继续
  autoSend?: boolean                // 为真时落地后直接发送；缺省 false（仅预填）
  onComplete?: (result: HandoffCompletion) => void // 可选终态回调
}

/** 域调用：同步返回是否受理，不抛异常 */
export function submitHandoff(payload: HandoffPayload): HandoffResult  // { accepted, reason? }
/** 核心调用：一次性取走，取完即清 */
export function consumeHandoff(): HandoffPayload | null
/** 域调用：请求核心切到指定工作区并打开会话 */
export function requestConversationOpen(request: { sessionId: string; workspaceId?: string }): boolean
```

`accepted` 只表示交接已进入队列，不表示会话已创建。核心在建会话并完成提交后调用 `onComplete({ status:'committed', sessionId, workspaceId, title })`；失败或取消时也回调一次。业务域按需保存 `sessionId / workspaceId`，不需要时省略 `onComplete`。

#### 5.6.1 落盘归属：域不落盘（R4 / R5）

| # | 规则 | 违反后果 |
|---|---|---|
| R4 | **域不落盘**：域不得调用 `POST /api/files/upload`，也不得自己拼 `FileBlock.path`。文件由核心上传到「会话绑定的工作区」 | 文件落在错误工作区 → 后端按会话工作区解析后读不到 → 模型报 `file not found` |
| R5 | **域不预先传会话 id**：`HandoffPayload` 不放会话 id；核心建会话成功后通过 `onComplete` 回传 | 域无法预知核心会话 id，硬传必然与实际会话错配 |

**R4 豁免（2026-12-20，legal 案件看板）**：`POST /api/files/upload_project` 属**工作区资料入库**——落点为工作区根下由调用方指定的 `path`（legal 导入固定传 `materials`），不经会话、不产生 `FileBlock`、`session_id` 恒为 null，与"会话附件落盘"是两件事。域调用它导入案件资料不受 R4 约束（该接口本身有路径黑名单与 G5 元数据保护）；**会话附件仍一律 `File[]` 交核心**，R4 对附件的约束不变。已在 `domain-bundle-design.md` §8.5 登记；接口语义见 `docs/architecture/modules/12-web-layer.md`。

**R4 豁免（2026-12-22，personal 公众号写作）**：personal 无域后端，文章正文与图片落在文章工作区（`article-<8hex>`）内：`POST /api/files/write_text` 写 `article.md`，`POST /api/files/mkdir` 建 `images/`，`POST /api/files/upload_project` 上传图片到 `images/`，`POST /api/files/delete` 仅用于存量 `article.json` 迁移成功后的清理；元数据经核心受控通道 `PUT /api/workspaces/{id}/workbench-meta` 写入工作区根 `workbench-data.json`。以上均为**工作区文件落盘**，不经会话、不产生 `FileBlock`、`session_id` 恒为 null，不受 R4 约束；**会话附件仍一律 `File[]` 交核心**，R4 对附件的约束不变。已在 `domain-bundle-design.md` §8.5 登记；接口语义见 `docs/architecture/modules/12-web-layer.md`。

**域侧改为「只选择」**：选完文件做本地校验（后缀 / 大小 / 空文件），把 `File` 放进 `files` 交给核心。域内不再有「上传中 / 上传失败 / 重试」三态——上传状态由核心侧呈现。

**核心侧落地时序**（顺序不可调换）：校验技能 → 按目标工作区建会话并核对专家 → 进入 chat、原子切工作区/会话/prefill → 上传 → 填内容 → 发送。

- 异步等待期间不提前切工作区，也不提前离开来源页：失败/取消时来源组件仍保留输入与 `File`，由域显示原因并允许重试；
- 等待期间用户切工作区、切会话、离开当前域页面或重复点击当前域菜单，都会使旧交接取消；
- 建会话必须在上传前：上传要带 `session_id` 才能落进**本会话**的 inbox，否则落到后端自动创建的临时会话；
- 提交点在同一同步调用栈内切工作区、写会话和 prefill，之后才允许上传；
- 上传与 `chat.send` 的工作区必须与会话绑定的相同，否则后端直接拒绝本轮。

**交接事务必须可取消**：等待技能/建会话接口期间，用户切工作区、切会话、离开当前域页面、重复点击当前域菜单或发起新交接，旧交接立即失效。核心内部 prefill 绑定目标 `conversationId + workspaceId`，防止滞留载荷误发到无关会话。

**`autoSend` 已实现。** 域可传 `autoSend: true` 要求落地后直接发送；缺省为 `false`（仅预填）。核心 `ChatArea` 复用普通附件入口 `addFiles`，并通过发送按钮同一个 `submit` 发送。WS 未就绪时自动发送预填不消费，就绪后再应用；交接文件若因去重、数量、图片读取等原因未全部加入，或上传/发送失败，不自动发送且保留预填，避免把“请整理上传文件”发成零附件任务。只有消息已派发或进入持久 outbox 后才消费预填。

**五条硬规则**

| # | 规则 | 违反后果 |
|---|---|---|
| R1 | 域只调 `submitHandoff`，不 import 任何 store/context | 核心重构即静默失效 |
| R2 | `consumeHandoff` 一次性；落地载荷只能有一份，应用后清空 | 二次预填或滞留误投 |
| R3 | `autoSend` 必须走普通发送链路；WS 未就绪时不得伪造“已发送” | 本地假消息、真实任务未执行 |
| R4 | **域不落盘**：不得上传文件或拼 `FileBlock.path` | 工作区错配 → `file not found` |
| R5 | **域不预先传会话 id**；需要时从 `onComplete` 获取 | 域硬传会话 id 必然错配 |

**不放进去的东西**：模板结构、槽位元数据、业务类型枚举、模型与提示词、富文本样式、附件**二进制**、预先猜测的会话 ID。核心只吃纯文本 + `File` 引用，其余都是域的编辑期概念；会话 ID 只由核心在建会话成功后回传。

任务描述里「本次要什么产物」属于用户语义，不算模型提示词；域不得写工具名、调用步骤、脚本禁令与模型输出格式等执行编排，避免与技能契约形成双真源。

> `files` 是浏览器内存对象，不经网络、不入库、不落盘；二进制由域→核心→后端单向上传。handoff / prefill 不再保留 `attachments` 字段。消息协议中的 `AttachmentBlock[]` 与「我的文件引用」的 `kind:'ref'` 是其它链路，不属于 handoff。

**什么时候升级成带版本的正式协议**：出现第二个消费域、或核心需要独立发版时。届时把 `HandoffPayload` 升级为带 `apiVersion` / `kind` 坐标 + 协商报告的协议。**在此之前不要提前造协商层。**

> 时序与交接约束见上位规范 [业务域功能架构规范](./domain-bundle-design.md) §5.2。

### 5.7 域内交互归属

- 业务状态（当前页、选中项、详情 ID、表单草稿）归域自己，不写进核心 store。
- URL 由域维护，核心只读 `?domain=x&page=y`，不写域内参数。
- 加载态、空态、错误态在域内显式实现，不用通用 toast 掩盖业务失败。
- 域内跨页跳转（如"列表 → 详情"）用 URL 参数，不用全局状态。

---

## 六、命名与数据规范

| 对象 | 规则 | 示例 |
|---|---|---|
| 域名 | 小写单词，无连字符 | `demo`、`shop` |
| Python 类 | `<Domain><Role>` | `DemoBundle`、`DemoStore`、`DemoItemService` |
| 路由前缀 | `/api/<domain>/<resource>` | `/api/demo/items` |
| 数据表 | `pc_<domain>_<entity>` | `pc_demo_items` |
| 前端页面 | `<Domain><Name>Page.tsx` | `DemoOverviewPage.tsx` |
| 类型 | camelCase，与视图模型一致 | `itemId`、`createdAt` |
| 错误码 | `<domain>.<resource>.<reason>` | `demo.item.not_found` |
| SQL 脚本 | `<3 位序号>_<描述>.sql`，位于域包 `deploy/sql/` | `001_init.sql`、`002_add_index.sql` |

数据规范：

- DDL 由域包 `deploy/sql/*.sql` 持有，由核心启动时自动扫描执行；语句保持 `IF NOT EXISTS` 幂等，重复启动不报错。
- 域不读写其他域的表；跨域数据通过对方公开接口或核心能力获取。
- 单表主键优先使用可读短码或 UUID，与既有域保持一致。
- 时间统一存 UTC，出参按视图模型约定格式化。

---

## 七、错误与可观测

| 场景 | 处理 |
|---|---|
| 参数不合法 | 业务 API 返回 4xx 与错误码，不启动核心任务 |
| 业务对象不存在 | 返回 404 与错误码，不静默返回空结构 |
| 核心任务失败 | 保留业务数据，返回核心错误摘要，允许重试 |
| 结果校验失败 | 业务记录标记待处理，保留核心结果引用 |
| 重复提交 | 按 `client_request_id` 返回同一结果 |

日志要求：业务动作记录 `domain`、`action`、`target_id`、`operator`、`core_session_id`（如涉及核心任务）。禁止在日志中输出业务敏感原文、个人信息和完整输入内容；排障优先使用脱敏摘要、字段计数或关联 ID。

---

## 八、禁止清单

- 目录：`agents/`、`experts/`、`skills/`、`commands/`、`plugins/`、`.plugin/`、`mcp.json`。
- 代码：独立 Agent Loop、模型客户端封装、Provider 配置、域级工具注册、域级技能注入、域级治理 Reducer。
- 数据：与核心并行的会话表、消息表、运行状态表。
- 接口：`/api/<domain>/agent`、`/api/<domain>/skills`、`/api/<domain>/experts`。
- 前端：独立聊天应用、专家主页、专家团介绍页、与系统侧栏平行的自有导航。
- 前端依赖：import `@/stores/*`、`@/context/*`；或新增域复用 `ChatInputBox` 这类内部读写 store 的组件。跨页交接必须走 `@/domains/handoff`，不得直接写核心 store。

---

## 九、范本自检清单

- [ ] 域名在三处一致（`domains.yaml`、`pyproject.toml` entry point、前端分包目录名）；入口文件为 `subpackages/<域>/WorkbenchPage.tsx` 且导出 `WorkbenchPage`。
- [ ] `_manifest_generated.py` 由编译脚本生成，未被手改。
- [ ] `on_build_runtime` 调用了 `ctx.commit()`。
- [ ] Store 经 `ctx.register_store` 注册，路由经 `AppState.get_domain_store` 获取。
- [ ] 路由前缀只在 `register_route` 出现一次。
- [ ] `domain/` 无 IO 依赖，`persistence/` 不反向依赖 `services`。
- [ ] 状态流转集中在 `domain/rules.py`。
- [ ] 写接口具备 `client_request_id` 幂等处理。
- [ ] 业务表 DDL 位于域包 `deploy/sql/`，文件名带序号前缀且语句幂等。
- [ ] `on_build_infrastructure` 只注册 Store，未调用任何 schema / DDL 函数。
- [ ] 前端入口仍在分包根目录，样式只导入一次。
- [ ] 页切换同时更新 URL 并调用 `reportDomainPage`。
- [ ] 域分包内无 `@/stores`、`@/context` 的 import；若复用了内部依赖 store 的组件（如 `ChatInputBox`），已在 README 写明。
- [ ] 取 token 只经 `{apiUrl, getAuthToken, getAuthUserId}` 门面的 `getAuthToken()`，全文无 `localStorage['prismclaw.*']`。
- [ ] 需要交给核心页面执行的内容走 `submitHandoff`，未直接写核心 store。
- [ ] 若接 `autoSend`：走发送按钮同一链路，不在预填层另判连接状态（见 §5.6 R3）。
- [ ] 无第八节禁止清单中的任何目录或接口。
- [ ] `enabled: false` 时构建不报错，`enabled: true` 时菜单与页面正常出现。

---

## 十、从范本派生新域

1. 复制 `backend/src/subpackages/demo` → `backend/src/subpackages/<domain>`，全局替换 `demo` / `Demo` / `DEMO`。
2. 复制 `frontend/subpackages/demo` → `frontend/subpackages/<domain>`，同步替换导出的组件名。
3. 修改 `pyproject.toml` 的包名与 entry point。
4. 在域包内建 `deploy/sql/`，首个脚本命名 `001_init.sql`，写入幂等的业务表 DDL。
5. 在 `domains.yaml` 增加条目，声明菜单、分组、图标与启用状态。
6. 执行 `node scripts/compile/domains-registry.mjs`，确认三份产物均已生成。
7. `pip install -e backend/src/subpackages/<domain>`，重启服务验证菜单、页面与建表结果。
8. 按第九节清单自检，再开始写业务。

---

## 十一、待确认

- `demo` 是否需要落成可运行骨架（含一条示例资源的建表、列表、详情、状态流转），还是仅作为文档范本存在。
- 是否将“操作日志”“幂等键”抽为核心共享能力，避免每个域重复实现。
