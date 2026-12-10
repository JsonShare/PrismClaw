from __future__ import annotations

import json

from prismclaw.persistence.pg_checkpoint.store import _jsonb_safe


def test_jsonb_safe_escapes_nul_in_nested_values_and_keys() -> None:
    payload = {
        "tool": {"output": "before\x00after"},
        "rows": ["ok", {"\x00key": "value\x00"}],
        "already_escaped": r"literal \u0000 stays unchanged",
    }

    safe = _jsonb_safe(payload)
    encoded = json.dumps(safe, ensure_ascii=True)

    assert "\\u0000" not in encoded or "\\\\u0000" in encoded
    assert "\x00" not in encoded
    assert safe["tool"]["output"] == r"before\u0000after"
    assert safe["rows"][1][r"\u0000key"] == r"value\u0000"
    assert safe["already_escaped"] == r"literal \u0000 stays unchanged"
    json.loads(encoded)
