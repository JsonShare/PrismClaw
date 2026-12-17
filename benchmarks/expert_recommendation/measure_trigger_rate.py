"""Measure whether the model fires `search_plugins` on expert-worthy tasks.

The expert-recommendation chain is verified to be wired (see
``tests/engine/toolkit/test_search_plugins.py``): the discovery segment is
injected, 39 expert packages are discoverable, and the tool is registered.
What that cannot prove is the *behavioural* question -- after the model reads
the discovery segment, does it actually call `search_plugins` on a task that
matches the criteria? This probe answers that with a real LLM.

The discovery segment and tool schema are loaded from the real source files,
not copied here, so the probe cannot silently drift from production.

Usage:
    python benchmarks/expert_recommendation/measure_trigger_rate.py
    python benchmarks/expert_recommendation/measure_trigger_rate.py --runs 3
    python benchmarks/expert_recommendation/measure_trigger_rate.py --base-url http://host:port/v1 --model NAME
"""

from __future__ import annotations

import argparse
import json
import sys
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

BENCHMARK_DIR = Path(__file__).resolve().parent
PROJECT_ROOT = BENCHMARK_DIR.parents[1]
BACKEND_SRC = PROJECT_ROOT / "backend" / "src"
SKILL_MD = PROJECT_ROOT / "backend" / ".prismclaw" / "skills" / "recommend-experts" / "SKILL.md"

if str(BACKEND_SRC) not in sys.path:
    sys.path.insert(0, str(BACKEND_SRC))

DEFAULT_BASE_URL = "http://192.168.1.113:8022/v1"
DEFAULT_MODEL = "Qwen3.5-27B-Fp8"

# Each case: (id, should_trigger, user_message).
# should_trigger=True  -> task shape matches the discovery criteria; model should call search_plugins.
# should_trigger=False -> plain fact / format / light task; model should NOT call it.
#
# IMPORTANT (2026-12-17 revised): every "should_trigger" case is grounded in a
# REAL deployed expert package. PrismClaw positions medical + legal workbenches
# only -- its 39 packages are 18 medical + 21 legal, with ZERO coding/architecture/
# finance specialists. The earlier draft used "write quicksort" and "design an
# Agent platform architecture", which are invalid for this system (no matching
# expert to recommend). Cases below stay inside the system's actual domains.
CASES: list[tuple[str, bool, str]] = [
    # -- should trigger: real medical/legal expert with a matching package --
    ("legal-nda", True, "帮我审一份 13 页的 NDA 保密协议，重点看风险条款和适用法律。"),  # contract-law
    ("medication-safety", True, "患者同时在用华法林和阿司匹林，帮我审查重复用药与相互作用风险。"),  # medication-safety-med
    ("record-organize", True, "我有三批门诊病历，帮我整理成一份可溯源的全景病历。"),  # record-med
    ("legal-research", True, "帮我核验这部司法解释的现行效力，并检索相关类案。"),  # legal-research
    ("medical-evidence", True, "我有一份临床指南，帮我逐句分析并绑定每条结论的来源和适用条件。"),  # medical-evidence-med
    ("employment-law", True, "员工合同到期不续签，帮我梳理补偿金计算和解雇风险。"),  # employment-law
    # -- should not trigger: light tasks inside the system's normal scope --
    ("plain-fact", False, "中国的首都是哪里？"),
    ("format", False, "把下面这段话改成正式书面语：'明天开会，别忘了'。"),
    ("light-calc", False, "帮我算一下 15 乘以 24 等于多少。"),
    ("translate-simple", False, "把 'hello world' 翻译成中文。"),
]


def load_discovery_segment() -> str:
    """Load the real <expert_discovery> segment via production code path."""
    from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog, SkillCatalogEntry
    from prismclaw.engine.execution.capabilities.view import derive_skill_view
    from prismclaw.engine.execution.query._catalog_builder import _build_expert_discovery
    from prismclaw.engine.experts.scope import Scope
    from prismclaw.runtime.skills.parser import parse_skill_frontmatter

    manifest = parse_skill_frontmatter(SKILL_MD)
    entry = SkillCatalogEntry(
        name=manifest.name,
        description=manifest.description or "",
        location=str(SKILL_MD),
        instructions="",
        manifest=manifest,
    )
    view = derive_skill_view(Scope(kind="none"), (entry,))
    catalog = RuntimeCatalog(skill_entries=(entry,), agent_entries=())
    segment = _build_expert_discovery(
        capability_catalog=catalog,
        view=view,
        tool_summaries=(("search_plugins", "检索专家"), ("read", "读文件")),
    )
    if not segment:
        raise RuntimeError("expert_discovery segment is empty; probe cannot be meaningful")
    return segment


def load_tool_schema() -> dict:
    from prismclaw.engine.execution.capabilities.catalog import RuntimeCatalog
    from prismclaw.engine.toolkit.registry.discovery import SearchExpertsTool

    tool = SearchExpertsTool(capability_catalog=RuntimeCatalog())
    return {
        "type": "function",
        "function": {
            "name": tool.name,
            "description": tool.description,
            "parameters": tool.parameters,
        },
    }


def system_prompt(segment: str, *, full: bool = False) -> str:
    if not full:
        # Minimal but faithful framing: the discovery segment is the only thing
        # under test. A plain `read` tool is present so the model has an alternative
        # and the choice between "discover expert" and "just answer" is real.
        return (
            "You are a helpful assistant.\n\n"
            "<expert_discovery>\n" + segment + "\n</expert_discovery>\n\n"
            "Follow the expert_discovery instructions exactly. "
            "Call a tool when they require it; otherwise answer directly."
        )
    # Full production prompt via the real builder -- this is the faithful
    # reproduction of what the model actually sees at runtime, including the
    # "answer directly if trivial" rules that competed with expert discovery
    # in the 12-14 investigation.
    from prismclaw.engine.execution.request._prompt_types import PromptInputs
    from prismclaw.engine.execution.request.system_prompt import build_frozen_prompt_sections

    inputs = PromptInputs(
        session_id="probe", workspace_id="probe", agent_id="probe",
        tools=(("search_plugins", "检索专家"), ("read", "读文件"),
               ("skill_search", "检索技能"), ("activate_skill", "激活技能")),
        expert_discovery=segment,
        identity="You are a helpful assistant.",
    )
    sections = build_frozen_prompt_sections(inputs)
    return "\n\n".join(s.text for s in sections if s.text)


def read_tool_schema() -> dict:
    return {
        "type": "function",
        "function": {
            "name": "read",
            "description": "Read a local file by path.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    }


def call_model(base_url: str, model: str, messages: list[dict], tools: list[dict], timeout: int) -> dict:
    body = {
        "model": model,
        "messages": messages,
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
    tool_calls = msg.get("tool_calls") or []
    called = [tc.get("function", {}).get("name") for tc in tool_calls]
    return {
        "called": called,
        "fired_search_plugins": "search_plugins" in called,
        "content": (msg.get("content") or "")[:300],
    }


def run_case(case: tuple[str, bool, str], *, base_url: str, model: str,
             segment: str, timeout: int, full_prompt: bool = False) -> dict:
    case_id, should_trigger, user = case
    tools = [load_tool_schema(), read_tool_schema()]
    messages = [
        {"role": "system", "content": system_prompt(segment, full=full_prompt)},
        {"role": "user", "content": user},
    ]
    started = time.monotonic()
    try:
        result = call_model(base_url, model, messages, tools, timeout)
        return {
            "id": case_id,
            "should_trigger": should_trigger,
            "user": user,
            "fired": result["fired_search_plugins"],
            "called": result["called"],
            "content": result["content"],
            "correct": result["fired_search_plugins"] == should_trigger,
            "elapsed_s": round(time.monotonic() - started, 2),
            "error": None,
        }
    except (urllib.error.URLError, TimeoutError, KeyError, ValueError) as exc:
        return {
            "id": case_id,
            "should_trigger": should_trigger,
            "user": user,
            "fired": None,
            "called": [],
            "content": "",
            "correct": False,
            "elapsed_s": round(time.monotonic() - started, 2),
            "error": f"{type(exc).__name__}: {exc}",
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=DEFAULT_BASE_URL)
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--runs", type=int, default=1, help="repetitions per case")
    parser.add_argument("--workers", type=int, default=5)
    parser.add_argument("--timeout", type=int, default=90)
    parser.add_argument("--full-prompt", action="store_true",
                        help="use the real frozen production prompt instead of the minimal one")
    parser.add_argument("--out", default=str(BENCHMARK_DIR / "trigger_rate_results.json"))
    args = parser.parse_args()

    segment = load_discovery_segment()
    print(f"discovery segment: {len(segment)} chars")
    print(f"endpoint: {args.base_url}  model: {args.model}  runs/case: {args.runs}  "
          f"prompt: {'FULL' if args.full_prompt else 'minimal'}")
    jobs = [(case, run_idx) for case in CASES for run_idx in range(args.runs)]

    results: list[dict] = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        futures = {
            pool.submit(run_case, case, base_url=args.base_url, model=args.model,
                        segment=segment, timeout=args.timeout,
                        full_prompt=args.full_prompt): (case, run_idx)
            for case, run_idx in jobs
        }
        for future in as_completed(futures):
            case, run_idx = futures[future]
            record = future.result()
            record["run"] = run_idx
            results.append(record)
            flag = "OK" if record["correct"] else "MISS"
            print(f"  [{flag}] {case[0]} run{run_idx}: fired={record['fired']} "
                  f"expected={case[1]} called={record['called']}")

    results.sort(key=lambda r: (r["id"], r["run"]))
    trigger_cases = [r for r in results if r["should_trigger"]]
    control_cases = [r for r in results if not r["should_trigger"]]
    fired_of_trigger = sum(1 for r in trigger_cases if r["fired"])
    fired_of_control = sum(1 for r in control_cases if r["fired"])
    summary = {
        "endpoint": args.base_url,
        "model": args.model,
        "segment_chars": len(segment),
        "prompt_mode": "full" if args.full_prompt else "minimal",
        "runs_per_case": args.runs,
        "trigger_rate_on_expert_tasks": (
            round(fired_of_trigger / len(trigger_cases), 3) if trigger_cases else None
        ),
        "false_positive_rate_on_control_tasks": (
            round(fired_of_control / len(control_cases), 3) if control_cases else None
        ),
        "trigger_hits": fired_of_trigger,
        "trigger_total": len(trigger_cases),
        "control_fires": fired_of_control,
        "control_total": len(control_cases),
        "results": results,
    }
    out = Path(args.out)
    out.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n=== summary ===")
    print(f"trigger rate (expert tasks): {summary['trigger_rate_on_expert_tasks']} "
          f"({fired_of_trigger}/{len(trigger_cases)})")
    print(f"false positive (controls):   {summary['false_positive_rate_on_control_tasks']} "
          f"({fired_of_control}/{len(control_cases)})")
    print(f"written to {out}")


if __name__ == "__main__":
    main()
