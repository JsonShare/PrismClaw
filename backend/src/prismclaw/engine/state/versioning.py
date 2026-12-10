"""Strict current-version validation for persisted turn state.

The system has no released-state compatibility promise.  Missing version keys
mean "construct with current model defaults"; an explicitly old or unknown
version is rejected instead of being migrated or silently reset.
"""

from __future__ import annotations

from typing import Any

from prismclaw.engine.state.turn_state import (
    CanonicalDecisionState,
    CapabilityDecisionBundle,
    ForkPolicyDecision,
    MemoryHintPolicy,
    RequestAssemblyManifest,
)

CURRENT_CAPABILITY_DECISION_BUNDLE_SCHEMA_VERSION = "capability_decision_bundle.v3"
CURRENT_CANONICAL_DECISION_SCHEMA_VERSION = "canonical_decision.v3"
CURRENT_REPLACEMENT_STATE_SCHEMA_VERSION = "replacement_state.v1"
CURRENT_REQUEST_ASSEMBLY_MANIFEST_SCHEMA_VERSION = "request_assembly_manifest.v1"
CURRENT_TURN_STATE_SCHEMA_VERSION = "turn_state.v5"
CURRENT_TOOL_DISCOVERY_LEDGER_SCHEMA_VERSION = "tool_discovery_ledger.v1"
CURRENT_TOOL_DISCOVERY_RECORD_SCHEMA_VERSION = "tool_discovery_record.v1"

_NESTED_STATE_VERSIONS = {
    "canonical_decision_state": (
        CURRENT_CANONICAL_DECISION_SCHEMA_VERSION,
        "CanonicalDecisionState",
    ),
    "request_assembly_manifest": (
        CURRENT_REQUEST_ASSEMBLY_MANIFEST_SCHEMA_VERSION,
        "RequestAssemblyManifest",
    ),
    "replacement_state": (
        CURRENT_REPLACEMENT_STATE_SCHEMA_VERSION,
        "ReplacementState",
    ),
}


class UnsupportedStateSchemaVersionError(ValueError):
    pass


def _require_current_version(payload: dict[str, Any], current: str, name: str) -> None:
    version = payload.get("schema_version")
    if version is not None and version != current:
        raise UnsupportedStateSchemaVersionError(
            f"{name} schema version {version!r} is not supported; expected {current!r}"
        )


def migrate_turn_state_payload(payload: object) -> object:
    """Validate explicit versions and fill derived capability defaults.

    This function remains the Pydantic before-validator entry point.  It does
    not rename old fields or discard unknown nested state.
    """
    if not isinstance(payload, dict):
        return payload
    _require_current_version(payload, CURRENT_TURN_STATE_SCHEMA_VERSION, "TurnState")

    for field_name, (current, label) in _NESTED_STATE_VERSIONS.items():
        nested = payload.get(field_name)
        if isinstance(nested, dict):
            _require_current_version(nested, current, label)

    discovery_payload = payload.get("discovered_tool_ledger")
    if isinstance(discovery_payload, dict):
        _require_current_version(
            discovery_payload,
            CURRENT_TOOL_DISCOVERY_LEDGER_SCHEMA_VERSION,
            "ToolDiscoveryLedger",
        )
        records = discovery_payload.get("records")
        if isinstance(records, list):
            for record in records:
                if isinstance(record, dict):
                    _require_current_version(
                        record,
                        CURRENT_TOOL_DISCOVERY_RECORD_SCHEMA_VERSION,
                        "ToolDiscoveryRecord",
                    )

    bundle_payload = payload.get("capability_decision_bundle")
    if isinstance(bundle_payload, CapabilityDecisionBundle):
        _require_current_version(
            bundle_payload.model_dump(mode="json"),
            CURRENT_CAPABILITY_DECISION_BUNDLE_SCHEMA_VERSION,
            "CapabilityDecisionBundle",
        )
        if bundle_payload.decision_digest:
            return payload
    elif isinstance(bundle_payload, dict):
        _require_current_version(
            bundle_payload,
            CURRENT_CAPABILITY_DECISION_BUNDLE_SCHEMA_VERSION,
            "CapabilityDecisionBundle",
        )
        validated_bundle = CapabilityDecisionBundle.model_validate(bundle_payload)
        if validated_bundle.decision_digest:
            migrated = dict(payload)
            migrated["capability_decision_bundle"] = validated_bundle
            return migrated
    elif bundle_payload is not None:
        raise UnsupportedStateSchemaVersionError(
            "CapabilityDecisionBundle must be an object, model, or null"
        )

    canonical = CanonicalDecisionState.model_validate(
        payload.get("canonical_decision_state")
        or CanonicalDecisionState().model_dump(mode="json")
    )
    manifest = RequestAssemblyManifest.model_validate(
        payload.get("request_assembly_manifest")
        or RequestAssemblyManifest().model_dump(mode="json")
    )
    default_bundle = CapabilityDecisionBundle.from_contract(
        tool_governance=canonical.tool_governance_state,
        sandbox_policy=canonical.sandbox_policy_decision,
        memory_hint_policy=MemoryHintPolicy.from_manifest(manifest),
        fork_policy=ForkPolicyDecision.from_manifest(manifest),
    )
    migrated = dict(payload)
    migrated["capability_decision_bundle"] = default_bundle.model_dump(mode="json")
    return migrated


__all__ = [
    "CURRENT_CAPABILITY_DECISION_BUNDLE_SCHEMA_VERSION",
    "CURRENT_CANONICAL_DECISION_SCHEMA_VERSION",
    "CURRENT_REPLACEMENT_STATE_SCHEMA_VERSION",
    "CURRENT_REQUEST_ASSEMBLY_MANIFEST_SCHEMA_VERSION",
    "CURRENT_TURN_STATE_SCHEMA_VERSION",
    "UnsupportedStateSchemaVersionError",
    "migrate_turn_state_payload",
]
