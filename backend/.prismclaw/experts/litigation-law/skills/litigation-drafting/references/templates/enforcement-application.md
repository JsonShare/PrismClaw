---
template_code: enforcement-application
name: 执行申请书
category: enforcement
mode: traditional
dispute_type: 合同纠纷
court_level: 执行
version: "1"
legal_basis:
  - ref: 中华人民共和国民事诉讼法
    effective_from: 2024-01-01
    expires_at: null
review_by: 2027-01-01
owner: litigation-law
instruction: 生成执行申请书时按本模板结构收集申请执行人、被执行人、生效法律文书、执行请求与财产线索。
fields:
  - key: applicant_name
    label: 申请执行人姓名/名称
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 10
    span: 1
  - key: applicant_type
    label: 申请执行人主体类型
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
  - key: applicant_id
    label: 身份证号/统一社会信用代码
    type: text
    required: false
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 30
    span: 1
  - key: applicant_address
    label: 申请执行人住所地
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 40
    span: 2
  - key: respondent_name
    label: 被执行人姓名/名称
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 50
    span: 1
  - key: respondent_address
    label: 被执行人住所地
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 60
    span: 2
  - key: effective_doc
    label: 生效法律文书名称及案号
    type: text
    required: true
    placeholder: 如××人民法院（2025）京01民初××号民事判决书
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 70
    span: 2
  - key: effective_date
    label: 法律文书生效日期
    type: date
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 80
    span: 1
  - key: enforcement_court
    label: 执行法院
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 90
    span: 1
  - key: enforcement_request
    label: 执行请求
    type: textarea
    required: true
    placeholder: 列明请求强制执行的给付内容、行为或其他事项
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 100
    span: 2
  - key: enforcement_amount
    label: 执行标的金额（元）
    type: number
    required: true
    options: []
    validate:
      min: 0
      message: 金额应为非负数
    visibleWhen: null
    sortNo: 110
    span: 1
  - key: property_clues
    label: 被执行人财产线索
    type: textarea
    required: false
    placeholder: 如银行账户、不动产、车辆、股权等
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 120
    span: 2
  - key: signature
    label: 申请执行人（签名/盖章）
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 130
    span: 1
  - key: apply_date
    label: 申请日期
    type: date
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 140
    span: 1
---

# 执行申请书

**申请执行人：**{{applicant_name}}，{{applicant_type}}（{{applicant_id}}），住所地：{{applicant_address}}。

**被执行人：**{{respondent_name}}，住所地：{{respondent_address}}。

申请执行人与被执行人一案，依据 {{effective_doc}} 已发生法律效力，生效日期为 {{effective_date}}。被执行人至今未履行法律文书确定的义务。现依法申请强制执行。

## 执行请求

{{enforcement_request}}

执行标的金额合计人民币 {{enforcement_amount}} 元。

## 事实与理由

上述法律文书生效后，被执行人未在指定期间履行给付/行为义务。为维护申请执行人的合法权益，特依据《中华人民共和国民事诉讼法》申请强制执行。

[VERIFY:申请执行期间为二年，起算点须结合法律文书规定的履行期间最后一日核实；申请执行时效可能发生中断、中止]

## 财产线索

{{property_clues}}

[CITE:财产线索须尽量具体，可附财产保全裁定、银行账户信息或不动产登记信息]

此致

{{enforcement_court}}

申请执行人（签名/盖章）：{{signature}}

{{apply_date}}

> 来源说明：本模板依据中国法律文书实践与现行法律规定独立编写，未复制任何第三方模板正文；法规以最新有效发布版本为准。
