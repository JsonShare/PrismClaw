---
template_code: agency-opinion
name: 代理词
category: first
mode: traditional
dispute_type: 合同纠纷
court_level: 一审
version: "1"
legal_basis:
  - ref: 中华人民共和国民事诉讼法
    effective_from: 2024-01-01
    expires_at: null
  - ref: 中华人民共和国民法典
    effective_from: 2021-01-01
    expires_at: null
review_by: 2027-01-01
owner: litigation-law
instruction: 生成代理词时按本模板结构收集案件信息、代理意见要点、证据分析与法律依据，形成围绕争点的书面代理意见。
fields:
  - key: case_no
    label: 案号
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 10
    span: 1
  - key: case_name
    label: 案件名称
    type: text
    required: true
    placeholder: 如××与××买卖合同纠纷一案
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 20
    span: 2
  - key: court_name
    label: 审理法院
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 30
    span: 1
  - key: party_name
    label: 委托人（当事人）姓名/名称
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 40
    span: 1
  - key: party_role
    label: 委托人诉讼地位
    type: select
    required: true
    options:
      - value: 原告
        label: 原告
      - value: 被告
        label: 被告
      - value: 第三人
        label: 第三人
      - value: 上诉人
        label: 上诉人
      - value: 被上诉人
        label: 被上诉人
    validate: {}
    visibleWhen: null
    sortNo: 50
    span: 1
  - key: agent_name
    label: 代理人姓名
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 60
    span: 1
  - key: law_firm
    label: 律师事务所
    type: text
    required: false
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 70
    span: 1
  - key: opinion_focus
    label: 代理意见要点
    type: textarea
    required: true
    placeholder: 围绕争议焦点逐项写明代理观点
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 80
    span: 2
  - key: evidence_analysis
    label: 证据分析
    type: textarea
    required: false
    placeholder: 结合举证责任与证据证明力分析
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 90
    span: 2
  - key: legal_basis_cite
    label: 法律依据引用
    type: textarea
    required: false
    placeholder: 列明适用条款及效力状态
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 100
    span: 2
  - key: conclusion
    label: 结论性意见
    type: textarea
    required: true
    placeholder: 请求法庭采纳的具体结论
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 110
    span: 2
  - key: signature
    label: 代理人（签名）
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 120
    span: 1
  - key: opinion_date
    label: 出具日期
    type: date
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 130
    span: 1
---

# 代理词

**案号：**{{case_no}}

**案件名称：**{{case_name}}

**审理法院：**{{court_name}}

代理人 {{agent_name}}（{{law_firm}}）接受 {{party_role}} {{party_name}} 的委托，担任其在上述案件中的委托诉讼代理人。现结合庭审调查与在案证据，发表如下代理意见。

## 一、代理意见要点

{{opinion_focus}}

## 二、证据分析

{{evidence_analysis}}

[CITE:引用证据须标注证据编号、来源与证明目的，不得脱离在案材料作事实陈述]

## 三、法律依据

{{legal_basis_cite}}

[VERIFY:法条引用须核对现行有效版本、条款序号与本案适用情形]

## 四、结论性意见

{{conclusion}}

综上，恳请法庭依法采纳代理人的上述意见。

代理人（签名）：{{signature}}

{{opinion_date}}

> 来源说明：本模板依据中国法律文书实践与现行法律规定独立编写，未复制任何第三方模板正文；法规以最新有效发布版本为准。
