# 智能病历专家

把出院记录、化验单、影像与病理报告整理成单页全景病历 HTML，事实可溯源、冲突并列、缺失标待确认。

## 类型

Agent 型（单个 AI 专家），expertType = agent。

## 定位

只处理病历资料的结构化整理与页面生成：把散乱资料整理成一份可直接打开的全景病历页。与同域其他专家平级，跨域问题由专家团主理人编排。

## 能力

- 全景病历页：健康概览、全病程时间轴、指标趋势三视图，单文件自包含 HTML。
- 事实整理：患者与就诊、诊断与分期、关键指标、事件、文书、用药六类字段。
- 冲突保留：原文自相矛盾处并列保留，不替医生裁决。
- 缺口标注：资料没有的字段写「待确认」，不用演示值兜底。

## 使用示例

- 把这份出院记录和化验单整理成能点开看的全景病历页。
- 把这些影像和病理报告做成病程时间轴，按时间倒序。
- 整理成 MDT 投屏用的病历页，冲突项并列保留。

## 包结构

- `agents/record-med.md`：专家定义
- `skills/panoramic-record-html/`：全景病历生成技能（`SKILL.md` + `assets/` + `references/` + `scripts/`）
- `avatars/expert.png`：专家头像

## 与 clinical-med 的边界

| 任务 | 归属 |
|---|---|
| 从病历里抽要素（诊断、用药、检验） | `clinical-med:clinical-note-extract` |
| 写出院小结 / 病程记录 | `clinical-med:clinical-reports` |
| 把资料整理成全景病历 HTML 页 | `record-med:panoramic-record-html` |
