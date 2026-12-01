from __future__ import annotations


def derive_memory_session_key(session_id: str) -> str:
    """Derive the user/workspace-scoped ``session_key`` from a *session_id*.

    Three conventions are in use across the codebase:

    1. **SessionRouter path** — ``session_id = "{session_key}:s:{suffix}"``
       (the ``:s:`` segment is the random disambiguator).
    2. **Web chat path** — ``session_id = "web:{user_id}:{conversation_id}"``
       (optionally with a workspace segment before the conversation id).
    3. **Bare group key** — the session_id already IS the group key
       (e.g. ``web:admin``); it must pass through unchanged.

    SDD context-governance W10 (2026-08-21, root cause of "memory never
    recalled in web chat"): the previous implementation only handled the
    ``:s:`` convention, so every web-chat conversation
    (``web:admin:{conversation_id}``) queried the memory store under its own
    conversation-scoped key — matching zero entries, silently isolating each
    conversation from the user's 328 durable memories. The writer path used
    the same broken derivation, so web-chat captures were stranded under
    per-conversation keys too.
    """
    if ":s:" in session_id:
        return session_id.rsplit(":s:", 1)[0]
    # Web chat: drop the trailing conversation-id segment. Canonical web ids are
    # ``web:{user_id}:{workspace_id}:{conversation_id}`` (3 colons) — bare group
    # keys ``web:{user_id}:{workspace_id}`` (2 colons) must pass through unchanged
    # so that memory stays scoped by workspace.
    if session_id.count(":") >= 3:
        return session_id.rsplit(":", 1)[0]
    return session_id


def build_web_session_key(user_id: str, workspace_id: str | None = None) -> str:
    """Build the canonical web ``session_key`` — always workspace-scoped.

    Memory buckets (L1 index / L2-L3 rows) are keyed by this value, so a
    workspace segment must be present for every web session. Previously the
    default workspace was special-cased to ``web:{user_id}``, which pooled all
    conversations (and therefore all tasks) into one memory bucket.
    """
    wid = (workspace_id or "").strip() or "default"
    return f"web:{user_id}:{wid}"


def build_openapi_session_key(user_id: str, workspace_id: str | None = None) -> str:
    """OpenAI 兼容端点的 ``session_key`` —— 与 web 渠道**完全隔离**。

    不复用 ``web:`` 前缀，原因有二：

    1. ``web:`` 在十余处被当作安全边界校验（会话归属、接管校验、
       office/experts 权限，如 ``session_id.startswith(f"web:{user_id}:")``）。
       若 API 端点也用 ``web:``，这些校验会把 API 调用方当作 Web 用户放行，
       等于让第三方通过 API 读写 Web 会话。
    2. 记忆按 ``session_key`` 分桶，独立前缀天然实现渠道级记忆隔离。

    仍保留 workspace 段：不同工作区的 API 调用互不干扰，档位也各自解析。
    """
    wid = (workspace_id or "").strip() or "default"
    return f"openapi:{user_id}:{wid}"


__all__ = ["derive_memory_session_key", "build_web_session_key", "build_openapi_session_key"]
