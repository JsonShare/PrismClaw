"""Shell diagnostics for declared skill Python dependencies.

The probe runs in the actual runtime shell after PRISMCLAW_PYTHON/PYTHONPATH
are set. Successful checks are cached only in the writable skill target;
missing results are never cached, so a subsequent pip install is observed
immediately. No app-side interpreter result crosses the HTTP boundary.
"""

from __future__ import annotations

import json
from shlex import quote

from prismclaw.schema.services.skills import PythonRequirement

_PROBE = r"""
import hashlib, importlib.util, json, os, sys, time
from pathlib import Path
raw = os.environ.get("PRISMCLAW_SKILL_REQUIREMENTS", "[]")
reqs = json.loads(raw)
if not reqs:
    raise SystemExit(0)
target = Path(os.environ.get("PIP_TARGET", ""))
digest = hashlib.sha256(json.dumps(reqs, sort_keys=True).encode()).hexdigest()[:16]
stamp = target / f".prismclaw-python-ok-{digest}.json"
try:
    cached = json.loads(stamp.read_text())
    fresh = time.time() - stamp.stat().st_mtime < 300
    if fresh and cached.get("python") == sys.executable:
        raise SystemExit(0)
except (OSError, ValueError):
    pass
missing = []
for requirement in reqs:
    try:
        available = importlib.util.find_spec(requirement["import"]) is not None
    except (ImportError, ValueError):
        available = False
    if not available:
        missing.append(requirement)
if missing:
    print(
        "[prismclaw] 技能 " + os.environ.get("PRISMCLAW_SKILL_REF", "")
        + " 缺少 Python 模块：" + ", ".join(r["import"] for r in missing)
        + "；当前解释器：" + sys.executable
        + '；安装："$PRISMCLAW_PYTHON" -m pip install '
        + " ".join(r["package"] for r in missing)
        + "（PIP_TARGET 已指向当前技能可写目录，不要使用 sudo 或 --user）",
        file=sys.stderr,
    )
else:
    try:
        # Only successful checks are cached. Missing requirements never write
        # a stamp, so a subsequent pip install is observed immediately; the
        # five-minute TTL also bounds staleness after manual target changes.
        stamp.write_text(json.dumps({"python": sys.executable}))
    except OSError:
        pass
"""


def python_requirement_probe(
    requirements: list[PythonRequirement] | tuple[PythonRequirement, ...],
) -> str:
    """Return a non-failing bash statement that warns about missing imports."""
    if not requirements:
        return ""
    payload = json.dumps(
        [{"package": item.package, "import": item.import_name} for item in requirements],
        ensure_ascii=True,
    )
    return (
        f"PRISMCLAW_SKILL_REQUIREMENTS={quote(payload)} "
        f'"$PRISMCLAW_PYTHON" -c {quote(_PROBE)} >&2; '
    )
