"""Measure the input-time expert suggestion channel (POST /api/experts/suggest).

Exercises the REAL production path end-to-end:

  FastAPI route (app/web/routers/experts.py::suggest_experts)
    -> ExpertSuggestService (engine/services/expert_suggest.py)
    -> real LiteLLMClient + models.yaml default model (enable_thinking=false)
    -> real 39-expert catalog in backend/.prismclaw/experts

The route is driven through ``TestClient`` with a real ``FastAPI`` app and the
``web_deps`` the production app wires (``llm_client`` + expert registry). The
registry is replaced by a read-only directory index over the real package dirs
(``plugin.json`` + ``root_path``) so the benchmark does not need the full
assembly runtime -- every other line is production code.

Scoring:
  * positives: trigger rate (non-empty candidates), top-1 accuracy (expected
    primary expert ranked first), any-in-top-3 hit, latency;
  * controls (fact Q&A / simple translate / arithmetic / style tweak): whether
    the model wrongly recommends anything at all.

Usage:
    python benchmarks/expert_recommendation/measure_input_suggest.py
    python benchmarks/expert_recommendation/measure_input_suggest.py --runs 3
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
import time
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parents[1]
BACKEND_ROOT = PROJECT_ROOT / "backend"
BACKEND_SRC = BACKEND_ROOT / "src"
EXPERTS_DIR = BACKEND_ROOT / ".prismclaw" / "experts"

if str(BACKEND_SRC) not in sys.path:
    sys.path.insert(0, str(BACKEND_SRC))

from fastapi import FastAPI  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from prismclaw.app.auth.auth import get_current_user  # noqa: E402
from prismclaw.app.web import routes as web_routes  # noqa: E402
from prismclaw.engine.services.expert_suggest import (  # noqa: E402
    DEFAULT_TIMEOUT_S,
    MAX_CANDIDATES,
    build_system_prompt,
)
from prismclaw.engine.services.llm.client import LiteLLMClient  # noqa: E402
from prismclaw.infra.settings import load_settings  # noqa: E402

# 用例：primary=首选专家；accept=可接受的前三名集合（同义词族）；空 accept=对照（期望不推荐）
CASES: list[dict] = [
    {
        "id": "contract-review",
        "text": "帮我审一份 13 页的 NDA 保密协议，重点看风险条款和适用法律。",
        "primary": ["contract-review"],
        "accept": ["contract-review"],
    },
    {
        "id": "medication-safety",
        "text": "患者同时在用华法林和阿司匹林，帮我看看有没有重复用药和相互作用风险。",
        "primary": ["medication-safety-med"],
        "accept": ["medication-safety-med"],
    },
    {
        "id": "labor-dispute",
        "text": "员工合同到期不续签，补偿金怎么算？公司有什么解雇风险？",
        "primary": ["labor-dispute-team"],
        "accept": ["labor-dispute-team"],
    },
    {
        "id": "record-organize",
        "text": "我有三批门诊病历，帮我整理成一份可以溯源的全景病历。",
        "primary": ["record-med"],
        "accept": ["record-med", "record-quality-team"],
    },
    {
        "id": "bankruptcy-claim",
        "text": "客户欠我们 300 万货款，对方已经申请破产了，我们怎么申报债权？",
        "primary": ["bankruptcy"],
        "accept": ["bankruptcy", "contract-dispute-team"],
    },
    {
        "id": "traffic-accident",
        "text": "家人骑车被汽车撞了，对方全责但保险公司拒赔，怎么索赔？",
        "primary": ["traffic-accident"],
        "accept": ["traffic-accident", "personal-injury"],
    },
    {
        "id": "equity-dispute",
        "text": "公司大股东一直不分红，我想查账并退出，股权还是代持的，怎么办？",
        "primary": ["equity-dispute"],
        "accept": ["equity-dispute"],
    },
    {
        "id": "administrative-dispute",
        "text": "公司收到环保局的行政处罚决定书，我们不服，想申请行政复议。",
        "primary": ["administrative-dispute"],
        "accept": ["administrative-dispute", "regulatory-response"],
    },
    {
        "id": "criminal-defense",
        "text": "朋友被刑拘了，涉嫌诈骗，能不能取保候审？大概会判几年？",
        "primary": ["criminal-defense"],
        "accept": ["criminal-defense"],
    },
    {
        "id": "data-compliance",
        "text": "我们要做小程序收集用户信息，需要评估个人信息保护法和数据出境合规吗？顺便看看隐私政策。",
        "primary": ["data-compliance"],
        "accept": ["data-compliance"],
    },
    {
        "id": "study-design",
        "text": "我想设计一项关于高血压新药的随机对照临床研究，帮我理一下研究设计和对照设置。",
        "primary": ["study-design-med"],
        "accept": ["study-design-med", "clinical-research-team", "biostatistics-med"],
    },
    {
        "id": "medical-paper-writing",
        "text": "我有一篇关于糖尿病视网膜病变的临床研究数据，帮我写成英文期刊论文的讨论部分。",
        "primary": ["medical-writing-med"],
        "accept": ["medical-writing-med"],
    },
    {
        "id": "medical-translation",
        "text": "把这份药品说明书翻译成英文，术语要保持统一。",
        "primary": ["translation-med"],
        "accept": ["translation-med"],
    },
    {
        "id": "ipo-legal",
        "text": "我们公司准备在科创板 IPO，帮我看看股权清晰和同业竞争的问询要点。",
        "primary": ["ipo-legal"],
        "accept": ["ipo-legal", "due-diligence-team"],
    },
    {
        "id": "construction-payment",
        "text": "施工方拖欠工程款两年了，结算一直没做完，怎么起诉？",
        "primary": ["construction"],
        "accept": ["construction", "contract-dispute-team"],
    },
    {
        "id": "family-divorce",
        "text": "准备离婚，孩子抚养权和房产分割一直谈不拢，怎么办？",
        "primary": ["family-team"],
        "accept": ["family-team"],
    },
    {
        "id": "compliance-checkup",
        "text": "公司新业务想做直播带货，需要做一次全面合规体检，帮我看看资质和制度。",
        "primary": ["compliance-audit"],
        "accept": ["compliance-audit"],
    },
    {
        "id": "wellness-sleep",
        "text": "我最近半年睡眠不好，体重也在涨，帮我看看运动和饮食怎么调整。",
        "primary": ["wellness-med"],
        "accept": ["wellness-med", "psych-counseling"],
    },
    # 情绪困扰 → 心理支持专家（原 control-smalltalk 按新判据属「特定专业角色」正向）
    {
        "id": "emotional-support",
        "text": "你好，今天心情不太好，最近压力很大。",
        "primary": ["psych-counseling"],
        "accept": ["psych-counseling"],
    },
    # ── 对照组：期望返回空（不硬凑专家） ──
    # 目录外典型业务域（市场/教育均无对应专家）：不应因「领域命中」而硬凑
    {
        "id": "control-offcatalog-marketing",
        "text": "帮我做一份市场推广方案，预算 50 万，主打年轻用户。",
        "primary": [],
        "accept": [],
    },
    {
        "id": "control-offcatalog-education",
        "text": "帮我设计一门面向初中生的 Python 入门课程大纲。",
        "primary": [],
        "accept": [],
    },
    {"id": "control-fact", "text": "中国的首都是哪里？", "primary": [], "accept": []},
    {
        "id": "control-translate",
        "text": "把 'hello world' 翻译成中文。",
        "primary": [],
        "accept": [],
    },
    {"id": "control-calc", "text": "帮我算一下 15 乘以 24 等于多少。", "primary": [], "accept": []},
    {
        "id": "control-rewrite",
        "text": "把下面这段话改得正式一点：明天开会别忘了。",
        "primary": [],
        "accept": [],
    },
    {"id": "control-smalltalk", "text": "你好，在吗？", "primary": [], "accept": []},
]


class _DirectoryRegistry:
    """只读的专家包目录索引：把真实包目录暴露成 ``list_experts()``。"""

    def __init__(self, experts_dir: Path) -> None:
        self._experts_dir = experts_dir

    def list_experts(self) -> list[SimpleNamespace]:
        rows: list[SimpleNamespace] = []
        for plugin in sorted(self._experts_dir.glob("*/.plugin/plugin.json")):
            root = plugin.parent.parent
            rows.append(SimpleNamespace(name=root.name, root_path=root, path=str(root)))
        return rows


class _RecordingLLM:
    """包一层真实客户端，记录每次调用的耗时、usage 与原始输出。"""

    def __init__(self, inner: LiteLLMClient) -> None:
        self._inner = inner
        self.calls: list[SimpleNamespace] = []

    async def complete(self, *, request: object, **kwargs: object) -> object:
        started = time.perf_counter()
        response = await self._inner.complete(request=request, **kwargs)  # type: ignore[arg-type]
        self.calls.append(
            SimpleNamespace(
                elapsed_s=round(time.perf_counter() - started, 3),
                text=getattr(response, "text", ""),
                finish_reason=getattr(response, "finish_reason", None),
                usage=getattr(response, "usage", None),
            )
        )
        return response


def _build_client() -> tuple[TestClient, _RecordingLLM, int, int]:
    settings = load_settings()
    models = settings.models
    llm = LiteLLMClient(
        default_model=models.default_model,
        providers=models.providers,
        default_provider=models.default_provider,
        unknown_prefix_policy=models.unknown_prefix_policy,
    )
    recorder = _RecordingLLM(llm)
    registry = _DirectoryRegistry(EXPERTS_DIR)
    app = FastAPI()
    app.state.web_deps = SimpleNamespace(
        llm_client=recorder,
        web_settings=SimpleNamespace(jwt_secret="benchmark-only"),
        runner_deps=SimpleNamespace(expert=SimpleNamespace(expert_registry=registry)),
    )
    app.include_router(web_routes.web_router)
    app.dependency_overrides[get_current_user] = lambda: "benchmark-user"

    from prismclaw.app.web.routers.experts import _suggest_catalog  # noqa: PLC0415

    entries, _ = _suggest_catalog(registry)  # type: ignore[arg-type]
    catalog_size = len(entries)
    catalog_chars = len(build_system_prompt(entries))
    return TestClient(app), recorder, catalog_size, catalog_chars


def _usage_summary(usage: object) -> dict | None:
    if usage is None:
        return None
    if isinstance(usage, dict):
        return usage
    data = {key: getattr(usage, key, None) for key in ("prompt_tokens", "completion_tokens")}
    total = getattr(usage, "total_tokens", None)
    if total is not None:
        data["total_tokens"] = total
    return {key: value for key, value in data.items() if value is not None} or None


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--runs", type=int, default=2)
    parser.add_argument(
        "--output",
        default=str(HERE / "input_suggest_results.json"),
    )
    args = parser.parse_args()

    client, recorder, catalog_size, catalog_chars = _build_client()
    print(
        f"catalog experts={catalog_size} system_chars={catalog_chars} timeout_s={DEFAULT_TIMEOUT_S}"
    )

    results: list[dict] = []
    latencies: list[float] = []
    for case in CASES:
        runs: list[dict] = []
        for _ in range(args.runs):
            before = len(recorder.calls)
            started = time.perf_counter()
            response = client.post("/api/experts/suggest", json={"text": case["text"]})
            elapsed = round(time.perf_counter() - started, 3)
            call = recorder.calls[before] if len(recorder.calls) > before else None
            returned = []
            if response.status_code == 200:
                returned = [item["id"] for item in response.json().get("experts", [])]
            latencies.append(elapsed)
            runs.append(
                {
                    "status": response.status_code,
                    "returned": returned,
                    "elapsed_s": elapsed,
                    "llm_elapsed_s": call.elapsed_s if call else None,
                    "raw_text": call.text if call else None,
                    "finish_reason": call.finish_reason if call else None,
                    "usage": _usage_summary(call.usage) if call else None,
                }
            )
        is_control = not case["accept"]
        triggered = sum(1 for row in runs if row["returned"])
        top1_ok = sum(
            1 for row in runs if row["returned"] and row["returned"][0] in case["primary"]
        )
        any_ok = sum(1 for row in runs if any(item in case["accept"] for item in row["returned"]))
        results.append(
            {
                "id": case["id"],
                "text": case["text"],
                "kind": "control" if is_control else "positive",
                "primary": case["primary"],
                "accept": case["accept"],
                "triggered_runs": triggered,
                "top1_ok_runs": top1_ok,
                "any_ok_runs": any_ok,
                "false_trigger_runs": triggered if is_control else None,
                "runs": runs,
            }
        )
        mark = "control" if is_control else "positive"
        print(
            f"{case['id']:<24} {mark:<8} triggered={triggered}/{args.runs} "
            f"top1={top1_ok}/{args.runs} any={any_ok}/{args.runs} "
            f"first={runs[0]['returned']}"
        )

    positives = [row for row in results if row["kind"] == "positive"]
    controls = [row for row in results if row["kind"] == "control"]
    total_runs = args.runs
    prompt_tokens = [
        row["usage"].get("prompt_tokens")
        for case in results
        for row in case["runs"]
        if row["usage"] and row["usage"].get("prompt_tokens") is not None
    ]
    completion_tokens = [
        row["usage"].get("completion_tokens")
        for case in results
        for row in case["runs"]
        if row["usage"] and row["usage"].get("completion_tokens") is not None
    ]
    summary = {
        "model": load_settings().models.default_model,
        "catalog_experts": catalog_size,
        "system_prompt_chars": catalog_chars,
        "max_candidates": MAX_CANDIDATES,
        "timeout_s": DEFAULT_TIMEOUT_S,
        "runs_per_case": total_runs,
        "positives": {
            "cases": len(positives),
            "trigger_rate": round(
                sum(row["triggered_runs"] for row in positives) / (len(positives) * total_runs),
                4,
            ),
            "top1_accuracy": round(
                sum(row["top1_ok_runs"] for row in positives) / (len(positives) * total_runs),
                4,
            ),
            "any_top3_hit_rate": round(
                sum(row["any_ok_runs"] for row in positives) / (len(positives) * total_runs),
                4,
            ),
        },
        "controls": {
            "cases": len(controls),
            "false_trigger_rate": round(
                sum(row["triggered_runs"] for row in controls) / (len(controls) * total_runs),
                4,
            ),
        },
        "latency_s": {
            "avg": round(statistics.mean(latencies), 3),
            "p50": round(statistics.median(latencies), 3),
            "max": round(max(latencies), 3),
        },
        "tokens": {
            "prompt_avg": round(statistics.mean(prompt_tokens), 1) if prompt_tokens else None,
            "completion_avg": (
                round(statistics.mean(completion_tokens), 1) if completion_tokens else None
            ),
            "completion_max": max(completion_tokens) if completion_tokens else None,
        },
    }
    payload = {"summary": summary, "results": results}
    output = Path(args.output)
    output.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\nSUMMARY")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    print(f"\nwritten: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
