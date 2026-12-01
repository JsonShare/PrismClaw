---
template_code: civil-complaint
name: 民事起诉状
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
instruction: 生成民事起诉状时按本模板结构收集当事人、诉讼请求、事实与理由、管辖依据。
fields:
  - key: plaintiff_name
    label: 原告姓名/名称
    type: text
    required: true
    placeholder: 自然人填姓名，法人或其他组织填全称
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 10
    span: 1
  - key: plaintiff_type
    label: 原告主体类型
    type: select
    required: true
    options:
      - value: 自然人
        label: 自然人
      - value: 法人
        label: 法人
      - value: 其他组织
        label: 其他组织
    validate: {}
    visibleWhen: null
    sortNo: 20
    span: 1
  - key: plaintiff_id
    label: 身份证号/统一社会信用代码
    type: text
    required: true
    options: []
    validate:
      pattern: '^[0-9A-Z]{15,18}$'
      message: 请填写有效的身份证号或统一社会信用代码
    visibleWhen: null
    sortNo: 30
    span: 1
  - key: plaintiff_address
    label: 原告住所地
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 40
    span: 2
  - key: plaintiff_contact
    label: 原告联系电话
    type: text
    required: false
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 50
    span: 1
  - key: defendant_name
    label: 被告姓名/名称
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 60
    span: 1
  - key: defendant_type
    label: 被告主体类型
    type: select
    required: true
    options:
      - value: 自然人
        label: 自然人
      - value: 法人
        label: 法人
      - value: 其他组织
        label: 其他组织
    validate: {}
    visibleWhen: null
    sortNo: 70
    span: 1
  - key: defendant_id
    label: 被告身份证号/统一社会信用代码
    type: text
    required: false
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 80
    span: 1
  - key: defendant_address
    label: 被告住所地
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 90
    span: 2
  - key: defendant_contact
    label: 被告联系电话
    type: text
    required: false
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 100
    span: 1
  - key: claims
    label: 诉讼请求
    type: textarea
    required: true
    placeholder: 逐项列明请求法院判令的事项
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 110
    span: 2
  - key: claim_amount
    label: 诉讼请求金额（元）
    type: number
    required: true
    options: []
    validate:
      min: 0
      message: 金额应为非负数
    visibleWhen: null
    sortNo: 120
    span: 1
  - key: facts
    label: 事实与理由
    type: textarea
    required: true
    placeholder: 按时间顺序陈述事实经过、权利义务与违约情形
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 130
    span: 2
  - key: jurisdiction_basis
    label: 管辖依据
    type: text
    required: true
    placeholder: 如被告住所地、合同履行地或书面管辖协议
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 140
    span: 2
  - key: evidence_list
    label: 证据清单
    type: textarea
    required: false
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 150
    span: 2
  - key: court_name
    label: 受理法院
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 160
    span: 1
  - key: agent_name
    label: 委托诉讼代理人
    type: text
    required: false
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 170
    span: 1
  - key: signature
    label: 具状人（签名/盖章）
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 180
    span: 1
  - key: filing_date
    label: 起诉日期
    type: date
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 190
    span: 1
---

# 民事起诉状

**原告：**{{plaintiff_name}}，{{plaintiff_type}}（{{plaintiff_id}}），住所地：{{plaintiff_address}}，联系电话：{{plaintiff_contact}}。

**被告：**{{defendant_name}}，{{defendant_type}}（{{defendant_id}}），住所地：{{defendant_address}}，联系电话：{{defendant_contact}}。

[VERIFY:当事人主体资格、住所地与联系方式须与身份证明或工商登记信息一致]

## 诉讼请求

{{claims}}

以上诉讼请求金额合计人民币 {{claim_amount}} 元。

## 事实与理由

{{facts}}

## 管辖依据

{{jurisdiction_basis}}

[VERIFY:管辖须结合被告住所地、合同履行地、侵权行为地或书面管辖协议核实，注意专属管辖与级别管辖]

## 证据清单

{{evidence_list}}

[CITE:证据须逐项列明名称、来源、页数及证明目的，并附证据材料副本]

此致

{{court_name}}

具状人（签名/盖章）：{{signature}}

委托诉讼代理人：{{agent_name}}

{{filing_date}}

> 来源说明：本模板依据中国法律文书实践与现行法律规定独立编写，未复制任何第三方模板正文；法规以最新有效发布版本为准。
