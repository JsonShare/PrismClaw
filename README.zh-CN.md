<div align="center">

<img src="./docs/website/assets/readme/logo.png" width="88" alt="PrismClaw" />

# PrismClaw

**PrismClaw 是开源自托管的多用户 AI Agent 工作台：内置医疗、法律领域的 AI 专家，任务在机构自己的服务器上完成，交付为可直接使用的 Word、PDF、Excel 文件，数据全程不出域。**

[快速开始](#快速开始) · [功能](#功能) · [领域工作台](#领域工作台) · [路线图与限制](#路线图与已知限制) · [架构与文档](#架构与文档) · [社区与安全](#社区与安全) · [许可证](#许可证)

[![CI](https://github.com/JsonShare/PrismClaw/actions/workflows/tests.yml/badge.svg)](https://github.com/JsonShare/PrismClaw/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/github/license/JsonShare/PrismClaw?style=flat-square)](./LICENSE)

[English](./README.md) · **简体中文**

</div>

![新任务首页：描述需求后由对应专家接管，输入框下方提供场景快捷入口](./docs/website/assets/screenshots/核心系统-新任务-首页.png)

---

## 快速开始

单机部署需要 Docker Engine ≥ 25 与 Docker Compose ≥ 2.26，完整前置条件见[部署手册](./deploy/DEPLOY.md#11-通用前置条件)。

```bash
git clone https://github.com/JsonShare/PrismClaw.git
cd PrismClaw
cp deploy/.env.example deploy/.env      # 填写管理员引导密码等必填配置（清单见 §2.2）
bash deploy/scripts/init-configs.sh     # 生成容器视角配置覆盖
vim backend/configs/models.yaml        # 填写模型供应商与 API Key
make docker-build && make docker-run   # 构建并启动全部服务
curl http://localhost:8000/api/health  # 返回 healthy 即启动完成
```

首个管理员账号在首次启动时按 `deploy/.env` 中的 `PRISMCLAW_WEB_USER_BOOTSTRAP_ADMIN_ID`（默认 `admin`）与 `PRISMCLAW_WEB_USER_BOOTSTRAP_ADMIN_PASSWORD` 创建；引导密码随即失效，登录后请尽快修改。未配置宿主 Nginx 时，浏览器直接访问 <http://localhost:8080> 即可进入。

多 Worker 高可用部署、TLS、备份与故障排查见[部署手册](./deploy/DEPLOY.md)。

## 功能

每个会话由一位专家或一支专家团全程负责。复杂任务自动拆解，必要时派出多个子代理并行处理，超长任务自动压缩上下文而不丢失关键信息。

| 能力 | 说明 |
| --- | --- |
| 专家体系 | 内置 39 个专家包：33 位专家 + 6 支专家团（按 `backend/.prismclaw/experts` 下含 `.plugin/plugin.json` 的目录统计）。其中医疗 18 个（16 位专家、2 支专家团），法律 21 个（17 位专家、4 支专家团） |
| 文件生产技能 | 内置 Word 报告、Excel 表格、PPT 演示文稿、PDF、数据看板、学术论文、Word 表单等技能；各专家包另随包分发合同审查、病历整理等领域技能 |
| 记忆 | 四层结构：当前会话、已确认事实、固定办事流程、历史归档；空闲时自动整理，写入前审核、更新前校验 |
| 定时任务 | 支持按计划执行周期性工作，例如每周一早上汇总上周的合同审查记录 |
| 外部工具 | 支持接入机构自有的 MCP 工具服务，法律检索与联网搜索两个服务开箱即用；访问地址由管理员统一管控 |
| 多用户 | 一套部署可服务多名用户，各自的文件区、会话与记忆互相隔离 |
| 接入方式 | 网页对话，断线、刷新或更换设备后会话现场可恢复；后端提供 OpenAI 兼容接口，已有系统可直接接入 |

![专家与技能页面：专家、专家团与技能分页浏览，卡片标注各自适用场景](./docs/website/assets/screenshots/核心系统-专家技能.png)

![任务交付结果：左侧为执行过程与交付文件，右侧直接预览生成的 Word 文档](./docs/website/assets/screenshots/核心系统-新任务-交付结果.png)

### 安全与隔离

- **执行环境隔离**：AI 执行任务的沙箱与主系统分离，网络策略可在“受控联网”与“完全断网”之间调节，文件访问限定在指定目录
- **敏感信息拦截**：内容外发前自动检查，患者隐私等按规则拦截，涉及个人敏感信息需本人明确同意
- **用户数据隔离**：每位用户只能访问自己的文件区、会话与记忆，越权访问直接拒绝
- **工具白名单**：接入的外部工具只能访问配置允许的地址，超出即拒绝
- **可追溯与限流**：文件修改前自动快照、可一键回滚；统一登录并对高频请求自动限流；安全条件不满足时直接拒绝执行，不降级放行

## 领域工作台

当前内置医疗、法律两个领域工作台，在侧栏对应业务分组中切换。

### 医疗工作台

- **医学翻译**：面向病历、研究方案、随访材料的中英互译，自动识别源语言及中英混排文本；支持直接粘贴文本，或拖拽上传图片、PDF、Word、Excel 文件（单文件 ≤ 50MB）；内置 4 个场景模板——心衰随访摘要、研究方案英译中（区分 must/may）、随访曲线图注、复诊提醒；交付形式为分段双语对照并附完整译文全文
- **智能病历**：整合出院记录、化验单、影像与病理报告。上传资料时交付全景病历 HTML，包含病程时间轴、指标趋势、用药、冲突与缺失项；直接粘贴文本时返回可核对的结构化文字稿；缺项标注待确认，相互冲突的内容并列保留
- **专家与启用范围**：内置 16 位医疗专家与病历质控、临床研究 2 支专家团；当前默认开放医学翻译与智能病历两条链路，其余专家包待真实样例验收后逐项启用

> 医疗工作台不替代医院信息系统，不输出诊断结论，不静默执行敏感操作；所有产出需经具备资质的专业人员审核后使用。

![全景病历成品：单页网页呈现时间轴、指标趋势与用药，每个事实可回溯到原始材料](./docs/website/assets/screenshots/医疗工作台-智能病历-全景病历成品.png)

### 法律工作台

- **文书起草**：提供 25 种预置文书模板，覆盖一审、二审、再审、执行、客户、保全等类别（如民事起诉状、答辩状、代理词、上诉状、律师函）；也支持按“案由 × 文书类型”组合的要素式起草，以及不选模板、直接描述案情的自由起草；表单空缺逐项提示，交付 Word 文书与配套证据清单
- **合同审查**：支持上传 Word/PDF（≤ 50MB）或粘贴合同全文（≤ 20 万字）；可配置我方立场（甲方/乙方/中立）、审查口径（从宽/常规/从严）、合同类型与审阅人落款。交付物随输入形态变化：Word 合同为审查意见书 + 修订版 Word，PDF 为审查意见书 + 批注版 PDF，纯文本为审查意见书；本机保留最近 20 次审查记录，点击即可回到对应会话
- **法律知识库**：实测收录超过 120 万个文件，覆盖法律法规、行政法规、司法解释、地方性法规、司法案例等 17 类目录，其中地方性法规超过 100 万条；检索服务与约 8.7GB 语料随部署提供，挂载要求见[部署手册](./deploy/DEPLOY.md)
  - 提供法律法规、司法案例、立法资料三个检索范围，支持目录筛选、翻页与关键词高亮摘要；原文页支持规范引用一键复制、版本信息（现行状态、生效日期、官方来源）与超长文档续读
- **常用工具**：8 个完全在本机运行的计算器，不联网、不上传，案件数字不出本机——诉讼费（含减半与胜诉分担）、迟延履行金、经济补偿金（N / N+1 / 2N，含封顶判定）、风险代理收费上限（含禁止风险代理案由警示）、还款抵充逐期明细、违约责任测算（定金罚则与违约金调整临界线）、约定利率利息、金额大写转换；每项结果附逐步算式供人工复核。规则可能随政策变化的项目（如浮动利率）刻意不提供
- **专家与知识服务**：内置 17 位法律专家与 4 支专家团，覆盖合同、公司股权、并购、劳动、数据与 AI 合规、知识产权、商业诉讼、婚姻家事等领域；知识库由随系统附带的检索服务提供

![合同审查交付结果：左侧为逐条审查发现与风险分级，右侧直接预览批注版 PDF](./docs/website/assets/screenshots/法律工作台-合同审查-交付结果.png)

![法律知识库检索结果：关键词高亮摘要、结果分组与检索耗时](./docs/website/assets/screenshots/法律工作台-法律知识库-检索结果.png)

## 路线图与已知限制

### 自定义工作台（规划中，尚未开放）

**星辰大海 · 自定义工作台**面向医疗、法律之外的业务场景（护理质控、科研随访、采购合规、客服工单等），让机构无需写代码即可组装专属工作台：定义收集表单、选择负责的专家与技能、明确交付物，再由管理员一键发布到侧栏；发布时配置使用与管理权限，新工作台的文件区、会话与记忆默认独立，表单与流程变更留痕、可回退。该能力仍在建设中，将随版本逐步开放，当前版本尚不可用。

### 已知限制

- 项目目前处于 **beta** 阶段
- 执行环境隔离目前依赖 Linux；macOS 仅建议用于开发调试
- 未配置邮件服务时，用户注册与找回密码暂不可用；首个管理员通过上文的环境变量引导创建
- 办公、科研场景目前以通用 AI 助手能力提供，尚无专项工作台
- 内置知识库当前覆盖法律知识库与平台文档检索，更完整的知识库能力仍在规划中

## 架构与文档

系统按“界面 → 编排 → 运行 → 引擎 → 数据定义”五层组织，每层只向下依赖；医疗、法律等业务域独立打包，可按机构需要裁剪交付。服务本体无状态，支持多副本 active-active 部署与故障切换；任务沙箱采用双轨实现：单机全栈用容器化 Runtime-Agent，多 Worker 生产形态用进程级 bubblewrap。

技术栈：后端 Python 3.12 + FastAPI + SQLAlchemy + Redis + LiteLLM + MCP，前端 React + TypeScript + Vite，存储 PostgreSQL（VectorChord）+ Redis，部署 Docker Compose + Nginx；支持 JSON 日志、Prometheus 指标与 OpenTelemetry 链路追踪接入现有监控体系。

[![PrismClaw 五层架构与单次 run 生命周期](./docs/website/assets/readme/architecture.png)](./docs/architecture/diagrams/system-architecture.html)

<p align="center"><sub>点击架构图打开 <a href="./docs/architecture/diagrams/system-architecture.html">交互式架构图</a></sub></p>

| 文档 | 内容 |
| --- | --- |
| [架构文档](./docs/architecture/architecture-prismclaw.md) | 完整技术细节与技术选型 |
| [交互式架构图](./docs/architecture/diagrams/system-architecture.html) | 五层架构、数据流与单次 run 生命周期 |
| [模块深度设计](./docs/architecture/modules/) | 执行引擎、专家系统、技能系统、记忆、沙箱安全等模块设计 |
| [部署手册](./deploy/DEPLOY.md) | 部署命令、配置项、端口、备份、裁剪与故障排查 |

## 社区与安全

- 发现问题或有功能建议：提交 [Issue](https://github.com/JsonShare/PrismClaw/issues)
- 参与开发：阅读 [CONTRIBUTING.md](./CONTRIBUTING.md)
- 安全漏洞：请勿在公开 Issue 中披露，按 [SECURITY.md](./SECURITY.md) 说明的方式私下报告
- 项目由 [JsonShare](https://github.com/JsonShare) 维护

## 许可证

[MIT](./LICENSE)
