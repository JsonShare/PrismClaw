"""交付契约地基：声明 / 未声明 / 未知契约名三态 + 结果导向判定。"""

from __future__ import annotations

import pytest

from prismclaw.engine.execution.delivery.contracts import (
    DeliveryContract,
    UnknownDeliveryContractError,
    collect_contracts,
    contract_satisfied,
    get_contract,
    has_tool_exclusive_outbox,
    submit_tool_for,
)
from prismclaw.runtime.skills.parser import parse_skill_file
from prismclaw.schema.agent.types import RunRequest
from prismclaw.schema.shared.exceptions import SkillParseError


def _write_skill(tmp_path, frontmatter_lines: str) -> str:
    path = tmp_path / "SKILL.md"
    path.write_text(
        "---\nname: demo\ndescription: demo\n" + frontmatter_lines + "---\n\n正文\n",
        encoding="utf-8",
    )
    return str(path)


def test_contract_registry_known_and_unknown() -> None:
    contract = get_contract("contract-review")
    assert contract.name == "contract-review"
    assert contract.required_artifacts == ("outbox/*/*_审查意见书.md",)
    with pytest.raises(UnknownDeliveryContractError):
        get_contract("not-registered")


def test_collect_contracts_three_states() -> None:
    assert collect_contracts([None, None]) == ()
    assert collect_contracts(["contract-review", None, "contract-review"]) == (
        "contract-review",
    )
    with pytest.raises(UnknownDeliveryContractError):
        collect_contracts([None, "nope"])


def test_contract_satisfied_is_result_oriented() -> None:
    contract = get_contract("contract-review")
    assert contract_satisfied(
        contract,
        [
            "outbox/audit_1/协议_审阅修订版.docx",
            "outbox/audit_1/协议_审查意见书.md",
        ],
    )
    assert not contract_satisfied(contract, ["outbox/audit_1/协议_审阅修订版.docx"])
    # 段数不符不能靠 fnmatch 的跨目录 "*" 蒙混过关
    assert not contract_satisfied(
        contract, ["outbox/a/b/协议_审查意见书.md"]
    )
    assert not contract_satisfied(contract, ["outbox/协议_审查意见书.md"])
    assert not contract_satisfied(contract, [])


def test_parser_transfers_and_validates_contract(tmp_path) -> None:
    declared = parse_skill_file(_write_skill(tmp_path, "delivery_contract: contract-review\n"))
    assert declared.delivery_contract == "contract-review"

    undeclared = parse_skill_file(_write_skill(tmp_path, "category: 商事合同\n"))
    assert undeclared.delivery_contract is None

    with pytest.raises(SkillParseError):
        parse_skill_file(_write_skill(tmp_path, 'delivery_contract: ""\n'))


def test_run_request_defaults_to_no_contract() -> None:
    request = RunRequest(
        session_id="s1",
        workspace_id="w1",
        agent_id="a1",
        user_message="普通问答",
        sandbox_policy=object(),
    )
    assert request.delivery_contracts == ()


def test_outbox_write_policy_is_contract_declared() -> None:
    """写策略归属契约声明：contract-review 独占，新建契约默认不独占。"""
    assert get_contract("contract-review").tool_exclusive_outbox is True
    assert has_tool_exclusive_outbox(["contract-review"]) is True
    assert has_tool_exclusive_outbox([]) is False
    # 默认值必须保守：未显式声明的契约不能继承独占语义
    assert DeliveryContract(name="demo", required_artifacts=()).tool_exclusive_outbox is False
    with pytest.raises(UnknownDeliveryContractError):
        has_tool_exclusive_outbox(["nope"])


def test_submit_tool_is_contract_declared() -> None:
    """拦截理由里的提交入口名来自契约，不在拦截层硬编码业务工具。"""
    assert get_contract("contract-review").submit_tool == "submit_review_findings"
    assert submit_tool_for(["contract-review"]) == "submit_review_findings"
    # 未声明契约（普通 run / 非交付型）不推导提交入口
    assert submit_tool_for([]) is None
    with pytest.raises(UnknownDeliveryContractError):
        submit_tool_for(["nope"])
