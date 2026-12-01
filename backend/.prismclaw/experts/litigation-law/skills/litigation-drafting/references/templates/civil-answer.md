---
template_code: civil-answer
name: 民事答辩状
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
instruction: 生成民事答辩状时按本模板结构收集答辩人信息、案号、答辩请求、抗辩事实与证据。
fields:
  - key: case_no
    label: 案号
    type: text
    required: false
    placeholder: 已立案时填写
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 10
    span: 1
  - key: court_name
    label: 受理法院
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 20
    span: 1
  - key: defendant_name
    label: 答辩人（被告）姓名/名称
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 30
    span: 1
  - key: defendant_type
    label: 答辩人主体类型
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
    sortNo: 40
    span: 1
  - key: defendant_id
    label: 身份证号/统一社会信用代码
    type: text
    required: false
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 50
    span: 1
  - key: defendant_address
    label: 答辩人住所地
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 60
    span: 2
  - key: plaintiff_name
    label: 被答辩人（原告）姓名/名称
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 70
    span: 1
  - key: defense_request
    label: 答辩请求
    type: textarea
    required: true
    placeholder: 如请求驳回原告全部或部分诉讼请求
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 80
    span: 2
  - key: defense_opinion
    label: 答辩意见要点
    type: textarea
    required: true
    placeholder: 围绕原告主张逐项提出抗辩
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 90
    span: 2
  - key: facts
    label: 事实与理由
    type: textarea
    required: true
    placeholder: 陈述抗辩事实、法律依据与时效等程序抗辩
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 100
    span: 2
  - key: evidence_list
    label: 证据清单
    type: textarea
    required: false
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 110
    span: 2
  - key: agent_name
    label: 委托诉讼代理人
    type: text
    required: false
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 120
    span: 1
  - key: signature
    label: 答辩人（签名/盖章）
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 130
    span: 1
  - key: answer_date
    label: 答辩日期
    type: date
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 140
    span: 1
---

# 民事答辩状

**答辩人（被告）：**{{defendant_name}}，{{defendant_type}}（{{defendant_id}}），住所地：{{defendant_address}}。

**被答辩人（原告）：**{{plaintiff_name}}。

**案号：**{{case_no}}

答辩人因被答辩人诉 {{defendant_name}} 一案，现依法提出答辩意见如下。

## 答辩请求

{{defense_request}}

## 事实与理由

{{defense_opinion}}

{{facts}}

[VERIFY:诉讼时效、先履行抗辩、同时履行抗辩、不安抗辩等程序与实体抗辩须结合证据与合同约定核对]

## 证据清单

{{evidence_list}}

[CITE:反驳对方主张的证据须逐项列明名称、来源及证明目的，并注明证据副本]

此致

{{court_name}}

答辩人（签名/盖章）：{{signature}}

委托诉讼代理人：{{agent_name}}

{{answer_date}}

> 来源说明：本模板依据中国法律文书实践与现行法律规定独立编写，未复制任何第三方模板正文；法规以最新有效发布版本为准。
