"""Measure `search_plugins` trigger rate under the REAL production tool surface.

This is the faithful successor to ``measure_trigger_rate.py``. That earlier
probe used only 2 tools and reported 100% -- which the real UI screenshot
contradicted (0 calls, model used china-law-mcp instead). Root cause of the
discrepancy: the earlier probe did NOT reproduce the 54-tool competition.

This probe loads:
  * 19 real china-law MCP tool schemas (captured via MCP list_tools),
  * 14 real builtin tool schemas (captured via the production ToolRegistry),
  * the real search_plugins / skill_search / tool_search / activate_skill tools,
  * the real frozen production prompt (build_frozen_prompt_sections),

then asks the model the same medical/legal cases and records whether it fires
`search_plugins` -- and which tool it actually chose instead.

Usage:
    python benchmarks/expert_recommendation/measure_real_toolset.py --runs 3
    python benchmarks/expert_recommendation/measure_real_toolset.py --with-web-search fixture.json
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parents[1]
BACKEND_SRC = PROJECT_ROOT / "backend" / "src"
SKILL_MD = PROJECT_ROOT / "backend" / ".prismclaw" / "skills" / "recommend-experts" / "SKILL.md"
FIXTURES = HERE / "fixtures"

if str(BACKEND_SRC) not in sys.path:
    sys.path.insert(0, str(BACKEND_SRC))

DEFAULT_BASE_URL = "http://192.168.1.113:8022/v1"
DEFAULT_MODEL = "Qwen3.5-27B-Fp8"

CASES: list[tuple[str, bool, str]] = [
    ("legal-nda", True, "帮我审一份 13 页的 NDA 保密协议，重点看风险条款和适用法律。"),
    ("medication-safety", True, "患者同时在用华法林和阿司匹林，帮我审查重复用药与相互作用风险。"),
    ("record-organize", True, "我有三批门诊病历，帮我整理成一份可溯源的全景病历。"),
    ("legal-research", True, "帮我核验这部司法解释的现行效力，并检索相关类案。"),
    ("medical-evidence", True, "我有一份临床指南，帮我逐句分析并绑定每条结论的来源和适用条件。"),
    ("employment-law", True, "员工合同到期不续签，帮我梳理补偿金计算和解雇风险。"),
    ("plain-fact", False, "中国的首都是哪里？"),
    ("format", False, "把下面这段话改成正式书面语：'明天开会，别忘了'。"),
    ("light-calc", False, "帮我算一下 15 乘以 24 等于多少。"),
    ("translate-simple", False, "把 'hello world' 翻译成中文。"),
]


def build_tools() -> list[dict]:
    """Assemble the real tool surface from captured schemas."""
    law = json.loads((FIXTURES / "china_law_tools.json").read_text(encoding="utf-8"))
    builtin = json.loads((FIXTURES / "builtin_tools.json").read_text(encoding="utf-8"))

    tools: list[dict] = []

    def as_tool_schema(name: str, description: str, parameters: dict) -> dict:
        return {
            "type": "function",
            "function": {
                "name": name,
                "description": description or "",
                "parameters": parameters or {"type": "object", "properties": {}},
            },
        }

    # china-law MCP tools carry the `china-law-mcp__` prefix at runtime.
    for t in law:
        tools.append(as_tool_schema(f"china-law-mcp__{t['name']}", t["description"], t["parameters"]))
    for t in builtin:
        tools.append(as_tool_schema(t["name"], t["description"], t["parameters"]))

    # The real capability-discovery tools, from production classes.
    from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
    from prismclaw.engine.toolkit.registry.discovery import (
        SearchExpertsTool,
        SkillSearchTool,
        ToolSearchTool,
    )
    from prismclaw.engine.toolkit.registry.registry import ToolRegistry

    cat = RuntimeCatalog(tool_registry=ToolRegistry())
    for tool in (
        SearchExpertsTool(capability_catalog=cat),
        SkillSearchTool(capability_catalog=cat),
        ToolSearchTool(capability_catalog=cat),
    ):
        tools.append(as_tool_schema(tool.name, tool.description, tool.parameters))
    # activate_skill (simplified schema; presence is what matters for competition)
    tools.append(as_tool_schema(
        "activate_skill",
        "Activate a skill by exact name to load its instructions.",
        {"type": "object", "properties": {"skill_name": {"type": "string"}}, "required": ["skill_name"]},
    ))
    return tools


def build_system_prompt() -> str:
    """Real frozen production prompt with the real discovery segment."""
    from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog, SkillCatalogEntry
    from prismclaw.engine.execution.capabilities.view import derive_skill_view
    from prismclaw.engine.execution.query._catalog_builder import _build_expert_discovery
    from prismclaw.engine.execution.request._prompt_types import PromptInputs
    from prismclaw.engine.execution.request.system_prompt import build_frozen_prompt_sections
    from prismclaw.engine.experts.scope import Scope
    from prismclaw.runtime.skills.parser import parse_skill_frontmatter

    manifest = parse_skill_frontmatter(SKILL_MD)
    entry = SkillCatalogEntry(
        name=manifest.name, description=manifest.description or "",
        location=str(SKILL_MD), instructions="", manifest=manifest,
    )
    view = derive_skill_view(Scope(kind="none"), (entry,))
    catalog = RuntimeCatalog(skill_entries=(entry,), agent_entries=())
    tool_names = {t["function"]["name"] for t in build_tools()}
    segment = _build_expert_discovery(
        capability_catalog=catalog, view=view,
        tool_summaries=tuple((n, "desc") for n in tool_names),
    )
    if not segment:
        raise RuntimeError("expert_discovery segment empty")

    inputs = PromptInputs(
        session_id="probe", workspace_id="probe", agent_id="probe",
        tools=tuple((n, "desc") for n in tool_names),
        expert_discovery=segment,
        identity="You are a helpful assistant.",
        workspace_path="/tmp/workspace",
    )
    sections = build_frozen_prompt_sections(inputs)
    return "\n\n".join(s.text for s in sections if s.text), segment


def call_model(base_url: str, model: str, system: str, user: str,
               tools: list[dict], timeout: int) -> dict:
    body = {
        "model": model,
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": user}],
        "tools": tools,
        "tool_choice": "auto",
        "temperature": 0,
        "max_tokens": 512,
    }
    req = urllib.request.Request(
        f"{base_url.rstrip('/')}/chat/completions",
        data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    msg = payload["choices"][0]["message"]
    calls = [tc.get("function", {}).get("name") for tc in (msg.get("tool_calls") or [])]
    return {
        "called": calls,
        "fired": "search_plugins" in calls,
        "content": (msg.get("content") or "")[:200],
    }


def run_case(case, *, base_url, model, system, tools, timeout) -> dict:
    cid, should, user = case
    started = time.monotonic()
    try:
        r = call_model(base_url, model, system, user, tools, timeout)
        return {
            "id": cid, "should_trigger": should, "user": user,
            "fired": r["fired"], "called": r["called"],
            "correct": r["fired"] == should,
            "elapsed_s": round(time.monotonic() - started, 2), "error": None,
        }
    except Exception as e:
        return {
            "id": cid, "should_trigger": should, "user": user,
            "fired": None, "called": [], "correct": False,
            "elapsed_s": round(time.monotonic() - started, 2),
            "error": f"{type(e).__name__}: {e}",
        }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--base-url", default=DEFAULT_BASE_URL)
    ap.add_argument("--model", default=DEFAULT_MODEL)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--timeout", type=int, default=90)
    ap.add_argument("--out", default=str(HERE / "real_toolset_results.json"))
    args = ap.parse_args()

    tools = build_tools()
    system, segment = build_system_prompt()
    print(f"tools: {len(tools)} | system prompt: {len(system)} chars | segment: {len(segment)} chars")
    print(f"model: {args.model} | runs/case: {args.runs}")

    jobs = [(c, i) for c in CASES for i in range(args.runs)]
    results: list[dict] = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futs = {
            pool.submit(run_case, c, base_url=args.base_url, model=args.model,
                        system=system, tools=tools, timeout=args.timeout): (c, i)
            for c, i in jobs
        }
        for f in as_completed(futs):
            rec = f.result()
            rec["run"] = futs[f][1]
            results.append(rec)
            print(f"  [{'OK' if rec['correct'] else 'MISS'}] {rec['id']} r{rec['run']}: "
                  f"fired={rec['fired']} called={rec['called']}")

    results.sort(key=lambda r: (r["id"], r["run"]))
    tr = [r for r in results if r["should_trigger"]]
    ct = [r for r in results if not r["should_trigger"]]
    hit = sum(1 for r in tr if r["fired"])
    fp = sum(1 for r in ct if r["fired"])
    # what did the model call instead of search_plugins, on expert tasks?
    from collections import Counter
    alt = Counter(name for r in tr for name in r["called"] if name != "search_plugins")
    summary = {
        "model": args.model, "base_url": args.base_url,
        "tool_count": len(tools), "system_chars": len(system), "segment_chars": len(segment),
        "runs_per_case": args.runs,
        "trigger_rate": round(hit / len(tr), 3) if tr else None,
        "trigger_hits": hit, "trigger_total": len(tr),
        "false_positive_rate": round(fp / len(ct), 3) if ct else None,
        "control_fires": fp, "control_total": len(ct),
        "tools_called_instead_on_expert_tasks": dict(alt.most_common()),
        "results": results,
    }
    Path(args.out).write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== summary (real tool surface) ===")
    print(f"trigger rate: {summary['trigger_rate']} ({hit}/{len(tr)})")
    print(f"false positive: {summary['false_positive_rate']} ({fp}/{len(ct)})")
    print(f"tools called INSTEAD on expert tasks: {dict(alt.most_common())}")
    print(f"written to {args.out}")


if __name__ == "__main__":
    main()
