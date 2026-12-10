from __future__ import annotations

import pytest
from pydantic import ValidationError

from prismclaw.engine.state.turn_state import (
    CapabilityDecisionBundle,
    ReplacementState,
    TurnState,
    resolve_capability_decision_bundle,
    restore_replacement_state,
)


def test_missing_versions_use_current_model_defaults() -> None:
    state = TurnState.model_validate({})

    assert state.schema_version == "turn_state.v5"
    assert state.replacement_state.schema_version == "replacement_state.v1"


@pytest.mark.parametrize(
    "payload",
    [
        {"schema_version": "turn_state.v2"},
        {
            "canonical_decision_state": {
                "schema_version": "canonical_decision.v1"
            }
        },
        {
            "capability_decision_bundle": {
                "schema_version": "capability_decision_bundle.v1"
            }
        },
        {
            "replacement_state": {
                "schema_version": "replacement_state.v0",
                "seen_ids": ["call-1"],
            }
        },
        {
            "discovered_tool_ledger": {
                "schema_version": "tool_discovery_ledger.v0"
            }
        },
        {
            "discovered_tool_ledger": {
                "records": [
                    {"schema_version": "tool_discovery_record.v0"}
                ]
            }
        },
    ],
)
def test_explicit_old_versions_are_rejected_without_migration(payload: dict) -> None:
    with pytest.raises(ValidationError) as exc_info:
        TurnState.model_validate(payload)
    assert "is not supported" in str(exc_info.value)


@pytest.mark.parametrize(
    "payload",
    [
        {
            "canonical_decision_state": {
                "schema_version": "canonical_decision.v3",
                "provider_capability_profile": {},
            }
        },
        {
            "capability_decision_bundle": {
                "schema_version": "capability_decision_bundle.v3",
                "provider_capability_profile": {},
            }
        },
        {"tool_pool_id": "legacy-fingerprint"},
    ],
)
def test_removed_state_fields_are_not_silently_dropped(payload: dict) -> None:
    with pytest.raises(ValidationError):
        TurnState.model_validate(payload)


def test_model_bundle_with_digest_is_not_rebuilt() -> None:
    bundle = CapabilityDecisionBundle(decision_digest="digest")
    state = TurnState(capability_decision_bundle=bundle)

    assert state.capability_decision_bundle.decision_digest == "digest"
    assert resolve_capability_decision_bundle(state).decision_digest == "digest"


def test_invalid_bundle_type_is_rejected() -> None:
    with pytest.raises(ValidationError, match="must be an object, model, or null"):
        TurnState.model_validate({"capability_decision_bundle": []})


def test_restore_rejects_old_replacement_map_and_version() -> None:
    with pytest.raises(ValueError, match="unsupported replacement state schema version"):
        restore_replacement_state({"call-1": "old text"})  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="unsupported replacement state schema version"):
        restore_replacement_state({"schema_version": "replacement_state.v0"})


def test_current_replacement_state_is_not_reset() -> None:
    replacement = ReplacementState()
    replacement.freeze_replacement("call-1", "frozen")
    payload = {
        "schema_version": "turn_state.v5",
        "replacement_state": replacement.model_dump(mode="json"),
    }

    state = TurnState.model_validate(payload)

    assert state.replacement_state.replacements == {"call-1": "frozen"}
    assert state.replacement_state.seen_ids == {"call-1"}
