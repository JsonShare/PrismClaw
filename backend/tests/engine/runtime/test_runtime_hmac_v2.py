"""runtime v2 HMAC 覆盖 method/path/raw query/body。"""

from __future__ import annotations

import os

os.environ["PRISMCLAW_SANDBOX_ENFORCE"] = "false"

import pytest

from prismclaw.engine.runtime import client as client_mod
from prismclaw.engine.runtime.agent import server as server_mod


def _signature(
    body: bytes,
    *,
    method: str = "GET",
    path: str = "/bash/jobs/job_1",
    query: str = "run_id=run-1&workspace_root=%2Fworkspace",
) -> str:
    return client_mod._sign_payload(
        body,
        "test-secret",
        "1",
        method=method,
        path=path,
        query=query,
    )


def test_client_and_server_accept_canonical_request(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server_mod, "HMAC_SECRET", "test-secret")
    signature = _signature(b"")

    assert server_mod._verify_hmac(
        b"",
        signature,
        method="GET",
        path="/bash/jobs/job_1",
        query="run_id=run-1&workspace_root=%2Fworkspace",
    )


@pytest.mark.parametrize(
    ("method", "path", "query", "body"),
    [
        ("POST", "/bash/jobs/job_1", "run_id=run-1&workspace_root=%2Fworkspace", b""),
        ("GET", "/bash/jobs/job_2", "run_id=run-1&workspace_root=%2Fworkspace", b""),
        ("GET", "/bash/jobs/job_1", "run_id=run-2&workspace_root=%2Fworkspace", b""),
        ("GET", "/bash/jobs/job_1", "run_id=run-1&workspace_root=%2Ftmp", b""),
        ("GET", "/bash/jobs/job_1", "run_id=run-1&workspace_root=%2Fworkspace", b"{}"),
    ],
)
def test_tampering_any_signed_component_is_rejected(
    monkeypatch: pytest.MonkeyPatch,
    method: str,
    path: str,
    query: str,
    body: bytes,
) -> None:
    monkeypatch.setattr(server_mod, "HMAC_SECRET", "test-secret")
    signature = _signature(b"")

    assert not server_mod._verify_hmac(
        body, signature, method=method, path=path, query=query
    )


def test_legacy_body_only_signature_is_rejected(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server_mod, "HMAC_SECRET", "test-secret")
    import hashlib
    import hmac

    digest = hmac.new(b"test-secret", b"", hashlib.sha256).hexdigest()
    assert not server_mod._verify_hmac(
        b"",
        f"v1:{digest}",
        method="GET",
        path="/bash/jobs",
        query="run_id=run-1",
    )


@pytest.mark.asyncio
async def test_http_client_get_signature_matches_actual_raw_query(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured: dict[str, str] = {}

    class _Response:
        status_code = 200

        def raise_for_status(self) -> None:
            return None

        def json(self) -> dict[str, object]:
            return {"jobs": []}

    class _Client:
        async def get(self, url: str, *, headers: dict[str, str]):
            captured["url"] = url
            captured["signature"] = headers["X-HMAC-Signature"]
            return _Response()

    async def _ensure_client(template_id: str) -> _Client:
        return _Client()

    monkeypatch.setattr(server_mod, "HMAC_SECRET", "test-secret")
    runtime = client_mod.WorkspaceRuntimeClient(hmac_secret="test-secret")
    monkeypatch.setattr(runtime, "_ensure_client", _ensure_client)

    jobs = await runtime.list_jobs(
        workspace_root="/workspace", run_id="run 1", session_id="s/1"
    )

    assert jobs == []
    assert "run_id=run%201" in captured["url"]
    path, _, query = captured["url"].partition("?")
    assert server_mod._verify_hmac(
        b"",
        captured["signature"],
        method="GET",
        path=path,
        query=query,
    )
