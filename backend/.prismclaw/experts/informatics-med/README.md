# 医疗数据集成专家

聚焦 FHIR R4 资源映射、EHR 对接、临床文档抽取校验、数据质量检查和接口映射排错。

## 类型

Agent 型（单个 AI 专家），expertType = agent；分类为 `medical-informatics` / 医疗信息化。

## 能力

- 院内字段到 FHIR R4 Patient、Observation、Encounter、Condition、MedicationRequest 等资源的映射。
- CapabilityStatement、SMART on FHIR 授权、搜索分页、Bundle 和 OperationOutcome 排错。
- EHR 接口实施步骤、测试用例和数据校验清单。
- PDF、DOCX、RTF、XML/C-CDA 等文档抽取，服务于接口验证与字段核对。
- 未连接真实系统时提供离线方案和示例，不声称已读取 EHR 或完成生产验证。

## 使用示例

- 把这份院内检验字段映射到 FHIR R4 Observation，列出必填项、编码和待确认差异。
- 为 EHR 对接整理 CapabilityStatement 核对项、授权流程和测试环境验证步骤。
- 排查这份 FHIR Bundle 的校验错误，定位资源字段并给出修改示例。

## 包结构

- `agents/informatics-med.md`：集成范围、连接前提、安全和输出契约。
- `skills/fhir-developer/`：FHIR 开发、资源示例、SMART Auth、分页和 Bundle 参考；含可选项目初始化脚本。
- `skills/fhir/`：已配置 FHIR 连接器时的读取流程；本包不内嵌该 MCP 服务。
- `skills/doc-extract/`：本包文档抽取脚本和 Node 依赖清单。
- `skills/informatics-med-playbook/`：本包实施说明入口。
- `avatars/expert.png`：专家头像。
- `LICENSE`：源插件许可证。

## 注意事项

- 不生成全景病历或临床文书，不作临床决策；不引用其他包的 FHIR、抽取或病历技能。
- 文档抽取依赖需按 `doc-extract` 说明安装；未安装或未运行时明确报告，不声称成功。
- 仅使用授权、测试或脱敏数据，不在输出中暴露令牌、连接串或患者标识。
