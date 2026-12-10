---
name: informatics-med-playbook
name_zh: 医疗数据集成资料索引
description: 本包 FHIR 映射、EHR 对接、文档抽取和数据校验资料的按需索引；不代表已连接外部 MCP、EHR 或真实患者数据。
category: 医疗信息化
---

# 医疗数据集成资料索引

## 资料索引

- `skills/fhir-developer/SKILL.md`：FHIR R4 资源、必填约束、Bundle、搜索、SMART Auth、错误码和实现示例。
- `skills/fhir-developer/references/`：资源示例、Bundle、分页和授权参考。
- `skills/fhir/SKILL.md`：仅在用户已配置并授权 FHIR 连接器时使用的读取流程；无连接器时改为离线方案。
- `skills/doc-extract/SKILL.md`：本包文档抽取脚本的安装、调用和表格识别限制。
- `skills/doc-extract/scripts/extract.ts`：文档抽取入口；依赖和运行结果须按实际环境确认。

## 使用约定

- 先确认任务是映射、接口实施、抽取校验还是排错，再读取对应资料，不一次加载全部内容。
- 不声称本包内嵌 FHIR MCP 或已连接医院系统；未实际调用工具时只能提供方案、示例和检查清单。
- 不读取其他专家包的 `fhir`、`doc-extract` 或病历抽取副本。
- 所有患者数据、令牌、连接串和服务地址在报告中按需脱敏；生产变更必须经机构授权并先在测试环境验证。
