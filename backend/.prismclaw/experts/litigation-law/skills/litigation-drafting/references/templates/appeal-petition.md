---
template_code: appeal-petition
name: 上诉状
category: second
mode: traditional
dispute_type: 合同纠纷
court_level: 二审
version: "1"
legal_basis:
  - ref: 中华人民共和国民事诉讼法
    effective_from: 2024-01-01
    expires_at: null
review_by: 2027-01-01
owner: litigation-law
instruction: 生成上诉状时按本模板结构收集上诉人、被上诉人、原审案号、上诉请求与上诉理由。
fields:
  - key: appellant_name
    label: 上诉人姓名/名称
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 10
    span: 1
  - key: appellant_type
    label: 上诉人主体类型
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
  - key: appellant_address
    label: 上诉人住所地
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 30
    span: 2
  - key: appellee_name
    label: 被上诉人姓名/名称
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 40
    span: 1
  - key: first_instance_court
    label: 一审法院
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 50
    span: 1
  - key: first_case_no
    label: 一审案号
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 60
    span: 1
  - key: appeal_court
    label: 二审法院
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 70
    span: 1
  - key: appeal_request
    label: 上诉请求
    type: textarea
    required: true
    placeholder: 明确请求撤销、改判或发回重审的具体范围
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 80
    span: 2
  - key: appeal_reasons
    label: 上诉理由
    type: textarea
    required: true
    placeholder: 围绕认定事实、证据采信与法律适用错误逐项论证
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 90
    span: 2
  - key: evidence_list
    label: 新证据清单
    type: textarea
    required: false
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 100
    span: 2
  - key: agent_name
    label: 委托诉讼代理人
    type: text
    required: false
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 110
    span: 1
  - key: signature
    label: 上诉人（签名/盖章）
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 120
    span: 1
  - key: appeal_date
    label: 上诉日期
    type: date
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 130
    span: 1
---

# 上诉状

**上诉人：**{{appellant_name}}，{{appellant_type}}，住所地：{{appellant_address}}。

**被上诉人：**{{appellee_name}}。

上诉人因与被上诉人一案，不服 {{first_instance_court}} 作出的 {{first_case_no}} 民事判决/裁定，现依法提起上诉。

## 上诉请求

{{appeal_request}}

## 上诉理由

{{appeal_reasons}}

[VERIFY:上诉请求不得超出原审诉讼请求范围；事实认定错误、证据采信错误与法律适用错误须分别对应论证]

## 新证据

{{evidence_list}}

[CITE:二审新证据须说明为何未在一审提交，并逐项列明证据名称与证明目的]

此致

{{appeal_court}}

上诉人（签名/盖章）：{{signature}}

委托诉讼代理人：{{agent_name}}

{{appeal_date}}

> 来源说明：本模板依据中国法律文书实践与现行法律规定独立编写，未复制任何第三方模板正文；法规以最新有效发布版本为准。
