---
template_code: property-preservation-application
name: 财产保全申请书
category: preservation
mode: traditional
dispute_type: 合同纠纷
court_level: 一审
version: "1"
legal_basis:
  - ref: 中华人民共和国民事诉讼法
    effective_from: 2024-01-01
    expires_at: null
review_by: 2027-01-01
owner: litigation-law
instruction: 生成财产保全申请书时按本模板结构收集申请人、被申请人、保全类型、保全金额、财产线索与担保方式。
fields:
  - key: applicant_name
    label: 申请人姓名/名称
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 10
    span: 1
  - key: respondent_name
    label: 被申请人姓名/名称
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 20
    span: 1
  - key: case_no
    label: 案号
    type: text
    required: false
    placeholder: 诉前保全尚未立案时可不填
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 30
    span: 1
  - key: court_name
    label: 受理法院
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 40
    span: 1
  - key: preservation_type
    label: 保全类型
    type: select
    required: true
    options:
      - value: 诉前保全
        label: 诉前保全
      - value: 诉讼保全
        label: 诉讼保全
      - value: 执行前保全
        label: 执行前保全
    validate: {}
    visibleWhen: null
    sortNo: 50
    span: 1
  - key: preservation_amount
    label: 申请保全金额（元）
    type: number
    required: true
    options: []
    validate:
      min: 0
      message: 金额应为非负数
    visibleWhen: null
    sortNo: 60
    span: 1
  - key: preservation_target
    label: 保全财产线索/对象
    type: textarea
    required: true
    placeholder: 列明拟查封、扣押、冻结的财产及其坐落、账号、登记信息
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 70
    span: 2
  - key: guarantee
    label: 担保方式
    type: textarea
    required: true
    placeholder: 如现金担保、保证人担保或保险公司保函
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 80
    span: 2
  - key: reasons
    label: 申请理由
    type: textarea
    required: true
    placeholder: 说明因何种情况可能使判决难以执行或造成其他损害
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 90
    span: 2
  - key: urgency
    label: 紧急情况说明
    type: textarea
    required: false
    placeholder: 诉前保全须说明不立即申请将造成难以弥补的损害
    options: []
    validate: {}
    visibleWhen:
      key: preservation_type
      equals: 诉前保全
    sortNo: 100
    span: 2
  - key: signature
    label: 申请人（签名/盖章）
    type: text
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 110
    span: 1
  - key: apply_date
    label: 申请日期
    type: date
    required: true
    options: []
    validate: {}
    visibleWhen: null
    sortNo: 120
    span: 1
---

# 财产保全申请书

**申请人：**{{applicant_name}}

**被申请人：**{{respondent_name}}

**案号：**{{case_no}}

**保全类型：**{{preservation_type}}

申请人因与被申请人一案，为防止被申请人转移、隐匿财产致使将来生效裁判难以执行，现依法申请财产保全。

## 申请事项

请求裁定查封、扣押、冻结被申请人名下价值人民币 {{preservation_amount}} 元的财产，具体线索如下：

{{preservation_target}}

## 事实与理由

{{reasons}}

申请人愿依法提供担保，担保方式如下：

{{guarantee}}

{{urgency}}

[VERIFY:保全范围应限于诉讼请求范围或与案件有关的财产；重复保全、超标的保全须先行核查]

[CITE:财产线索须提供明确指向，如不动产坐落及权证号、银行账号、车辆牌号或股权登记信息]

此致

{{court_name}}

申请人（签名/盖章）：{{signature}}

{{apply_date}}

> 来源说明：本模板依据中国法律文书实践与现行法律规定独立编写，未复制任何第三方模板正文；法规以最新有效发布版本为准。
