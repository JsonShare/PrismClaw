"""法律知识库 — 服务层。

职责：把「一次检索」封装成一个可查询进度的异步任务，并调用 MCP。

## 为什么必须是异步任务

已实测（china-law 全量语料，1,231,353 个 .md，query=违约金）：

    一次全量 china/national/acts       → 69.0 s（且前 100 行全挤在一个目录）
    逐目录并行，最慢的「地方」          → 15–17 s
    其余单目录（法律/行政法规/司法解释…）→ 0.2–5 s
    read_law(path)                      → 1.65 s

检索慢在 `git grep` 扫描，耗时与目录下的文件数成正比。**加 jurisdiction 限定
能显著加速**——这是本模块按目录并行检索的依据。

即便如此，最大的目录（地方，104 万个文件）仍需 17 秒，加之前端首次进入
还要建会话，同步接口体验依然差；故保留「建任务 → 轮询」形态。

## 为什么按目录并行而不是一次全量

除了快 4 倍，还有一个更硬的原因：`order=path` 下前 N 行会集中在一个目录，
全量检索时「违约金」的前 100 条全部落在「修改和废止」，
导致「法律法规」tab 一条结果都没有——用户会以为语料缺内容。
按目录并行后，每个目录各自取前 100 条，各 tab 都有真实结果。

## 为什么域自己连 MCP

`docs/architecture/biz_domain/domain-package-template.md` §4.1 硬规则：
`services/` 不得 import `prismclaw.engine` 内部模块。核心的 MCP 客户端在
`prismclaw.engine.mcp` 下，域用不了；核心也没有任何「调用某个工具」的 HTTP 端点。
故本域用 `mcp` 官方 SDK 直连 china-law-mcp 的 streamable-http 实例（地址见 mcp.json），
这也是「核心不做业务域兼容逻辑」的直接结果。核心 Agent 连的是**同一份实例**
（`backend/configs/mcp.json`），两边不会检索到不同版本的语料。

## 一次检索，一个 tab

每个 tab 检索自己的顶层目录集合（并行），见 `search_scope()`。
切 tab 会重新检索，但单 tab 只要 0.2–17 秒，不再是全量的 69 秒。

**但上游是串行的**：vendor 的 `mcp_server.py` 用「jobs 队列 + 单 worker 线程」应答
所有 `tools/call`，一个实例内同时只有一个检索在跑。这里并发发起 10 个目录的请求，
实际是排队执行、耗时相加；核心 Agent 的检索也排在同一个队列里。要真并行，得让
上游多开 worker 或按并发租约多起实例，不是本模块能解决的。
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import httpx2
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client

from ..domain.knowledge import (
    SCOPES_BY_KEY,
    JobStatus,
    SearchHit,
    SearchResult,
    dedupe_hits,
    parse_search_result,
)

logger = logging.getLogger(__name__)

# ── 配置 ─────────────────────────────────────────────────
# MCP 地址与核心 Agent 共用 backend/configs/mcp.json 的同一份配置：
# 本地开发 = 127.0.0.1:9003；容器部署由 deploy/configs/mcp.json 覆盖挂载
# = china-law-mcp:9003。不硬编码、不读独立环境变量，避免单源化之后
# 两条链路地址漂移（曾导致 app 容器内连 127.0.0.1 被拒、页面「服务未就绪」）。
MCP_CONNECTOR_NAME = "china-law-mcp"

# bridge 侧 GIT_TIMEOUT=120s；这里给到 240s，让 MCP 自己的超时先触发并返回
# 明确的「narrow it」错误，而不是我们这边先断掉、用户只看到一个空错误。
SEARCH_TIMEOUT_S = 240.0
READ_TIMEOUT_S = 60.0

# MCP `search_law` 的单次返回硬上限。实测传 200 也只回 100（不是文档写的 200），
# 所以这里是**实测值**，不是照抄参数范围。
MCP_MAX_RESULTS = 100

# 任务保留时长：够用户切走再回来，又不至于无限涨内存
JOB_TTL_S = 30 * 60


def mcp_url() -> str:
    # 与核心 Agent 共用同一份 mcp.json；配置缺失直接 fail-fast，不静默回退到本地地址。
    from prismclaw.infra.paths import resolve_project_root

    config_path = resolve_project_root() / "backend" / "configs" / "mcp.json"
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
        url = config["connectors"][MCP_CONNECTOR_NAME]["url"]
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise RuntimeError(
            f"法律 MCP 地址未配置：{config_path} 缺少 connectors.{MCP_CONNECTOR_NAME}.url"
        ) from exc
    if not isinstance(url, str) or not url.strip():
        raise RuntimeError(
            f"法律 MCP 地址无效：{config_path} 的 connectors.{MCP_CONNECTOR_NAME}.url"
        )
    return url.strip()


# ── MCP 客户端 ───────────────────────────────────────────


class KbUnavailableError(RuntimeError):
    """MCP 实例不可达。页面据此提示「知识库服务未启动」，而不是报 500。"""


KB_ERROR_HTTP_STATUS = {
    "act_not_found": 404,
    "article_not_found": 404,
    "ambiguous_act": 409,
    "ambiguous_article": 409,
    "invalid_argument": 422,
    "act_required": 422,
    "whole_act": 422,
    "upstream_error": 422,
    "timeout": 504,
    "unavailable": 503,
}


class KbToolError(RuntimeError):
    """A structured MCP tool failure with a stable domain status."""

    def __init__(
        self,
        message: str,
        *,
        status: str = "upstream_error",
        candidates: list[str] | None = None,
        resolution: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.candidates = candidates or []
        self.resolution = resolution


async def _call_tool(tool: str, args: dict[str, Any], timeout_s: float) -> dict[str, Any]:
    """调一次 MCP 工具，返回 structuredContent。

    每次新建会话：长连接在数十秒级调用下容易与 bridge 的 lifespan 竞争，
    重建成本（约百毫秒）相对检索本身可以忽略。

    **必须显式传入带长 read 超时的 http_client**：SDK 默认的 SSE read 超时是
    300 秒，但流式响应在服务端长时间计算期间是静默的（不刷心跳），实测会先
    被客户端判为「SSE stream ended without a response」——表现为检索永远失败，
    而服务端日志只有一条 200。这里把 read 拉到 timeout_s + 60 秒。
    """
    url = mcp_url()
    try:
        async with asyncio.timeout(timeout_s):
            async with httpx2.AsyncClient(
                timeout=httpx2.Timeout(30.0, read=timeout_s + 60.0)
            ) as client:
                # streamable_http_client 产出 (read, write) 二元组。
                async with streamable_http_client(url, http_client=client) as (read, write):
                    async with ClientSession(read, write) as session:
                        await session.initialize()
                        result = await session.call_tool(tool, args)
    except (TimeoutError, httpx2.TimeoutException) as exc:
        raise TimeoutError(f"检索超时（>{int(timeout_s)} 秒）") from exc
    except (
        OSError,
        ConnectionError,
        httpx2.NetworkError,
        httpx2.ProtocolError,
    ) as exc:
        # 面向用户的文案不带地址 / 端口 / 传输方式：页面只说明「服务暂时不可用」，
        # 排查所需的 url 与底层异常留在日志里。
        logger.warning("kb mcp unreachable url=%s: %s", url, exc)
        raise KbUnavailableError("法律知识库服务暂时不可用，请稍后重试") from exc
    except Exception as exc:  # noqa: BLE001 — SDK 的异常类型跨版本不稳定，统一归类
        name = type(exc).__name__
        if "Connect" in name or "Refused" in str(exc) or "ConnectionError" in name:
            logger.warning("kb mcp unreachable url=%s: %s", url, exc)
            raise KbUnavailableError("法律知识库服务暂时不可用，请稍后重试") from exc
        raise

    if result.is_error:
        detail = ""
        for block in result.content or []:
            text = getattr(block, "text", None)
            if text:
                detail = text
                break
        structured = dict(result.structured_content or {})
        error = structured.get("error")
        if isinstance(error, dict):
            resolution = error.get("resolution")
            resolution = resolution if isinstance(resolution, dict) else None
            candidates = (
                [str(item) for item in resolution.get("candidates", [])]
                if resolution is not None
                and isinstance(resolution.get("candidates"), list)
                else []
            )
            raise KbToolError(
                str(error.get("message") or detail or f"MCP 工具 {tool} 返回错误"),
                status=str(error.get("status") or "upstream_error"),
                candidates=candidates,
                resolution=resolution,
            )
        raise KbToolError(
            detail or f"MCP 工具 {tool} 返回错误", status="upstream_error"
        )

    return dict(result.structured_content or {})


async def _search_one_dir(query: str, jurisdiction: str) -> SearchResult:
    """单个语料目录的检索。"""
    payload = await _call_tool(
        "search_law",
        {
            "query": query,
            "kind": "laws",
            "jurisdiction": jurisdiction,
            # 不用 relevance：relevance 会按法聚合并丢行，
            # 分页要的是稳定可复现的行序，必须用 path。
            "order": "path",
            "max_results": MCP_MAX_RESULTS,
            "offset": 0,
        },
        SEARCH_TIMEOUT_S,
    )
    return parse_search_result(payload)


async def search_scope(query: str, scope: str) -> SearchResult:
    """按语料分类检索：对该分类下的每个顶层目录并行检索后合并。

    ## 为什么按目录检索

    每个 tab 只关心自己的目录集合。一次全量检索虽然走索引（0.12s），但
    `order=path` 下 100 行按目录分段聚集（实测「违约金」首页 100 行：
    公报 51 / 修改和废止 28 / 司法解释 19 / 党内法规 2），「案例」tab
    一条都拿不到。翻页累积要翻 19 页（4.16s）才能覆盖所有目录。

    按目录检索保证每个 tab 都有结果，且各目录互不挤占。

    ## 索引如何生效

    vendor 只在 `scoped(corpus, scope) == ''`（scope 正好是 corpus 根）时才问
    索引。传 `china/national/acts/地方` 这种子目录，vendor 会跳过索引。

    `official.py` 的 `_mount_search_index` 包装了 `index_counts` /
    `index_paths` / `index_lines`：当 scope 是本 corpus 的子目录时，索引函数
    自己补上 corpus，`LawIndex` 内部按 `path LIKE '地方/%'` 过滤。

    实测（query=违约金，热态）：

        地方   0.09s（索引前 16s）
        法律   0.09s
        案例   0.13s
        公报   0.13s

    ## 截断是真实的，必须上报

    每个目录单次最多取回 `MCP_MAX_RESULTS` 行。命中更多的目录（实测「地方」
    621 个文件）只取前 100，剩余部分由 `truncated_dirs` 标记，UI 必须提示
    用户细化关键词——不能假装结果完整。
    """
    spec = SCOPES_BY_KEY[scope]
    base = "china/national/acts"

    async def run(dir_name: str) -> tuple[str, SearchResult | None]:
        try:
            return dir_name, await _search_one_dir(query, f"{base}/{dir_name}")
        except (KbUnavailableError, TimeoutError):
            raise
        except Exception as exc:  # noqa: BLE001 — 单个目录失败不该拖垮整个检索
            logger.warning("kb dir search failed dir=%s: %s", dir_name, exc)
            return dir_name, None

    outcomes = await asyncio.gather(*(run(d) for d in spec.top_dirs))

    merged = SearchResult()
    truncated: list[str] = []
    failed: list[str] = []
    totals: dict[str, int] = {}
    total = 0
    exact = True
    provision = 0

    for dir_name, r in outcomes:
        if r is None:
            failed.append(dir_name)
            exact = False
            continue
        merged.hits.extend(r.hits)
        dir_total = r.total or 0
        totals[dir_name] = dir_total
        total += dir_total
        exact = exact and r.total_exact
        provision += r.provision_count or 0
        if r.next_offset is not None:
            # 该目录还有后续命中未取回
            truncated.append(dir_name)
            exact = False

    merged.total = total
    merged.total_exact = exact
    # 跨目录也可能出现同一 path:line 的重复命中（语料里存在交叉收录），
    # 合并后统一去重，避免结果条数虚高。
    merged.hits = dedupe_hits(merged.hits)
    merged.provision_count = provision
    merged.truncated_dirs = truncated
    merged.failed_dirs = failed
    merged.dir_totals = totals
    return merged


async def read_law(path: str, *, offset: int = 0) -> dict[str, Any]:
    """按 path 读原文。MCP 侧约 1.65 秒。

    `offset` 用于长文续读：MCP 对超过约 4 万字符的文件只返回前一段，
    并回 `text_part.next_offset`（实测案例 57,589 字符 → 首段 39,963）。
    传 offset 才能拿到后面的部分；不传即从头读。
    """
    args: dict[str, Any] = {"path": path}
    if offset:
        args["offset"] = offset
    return await _call_tool("read_law", args, READ_TIMEOUT_S)


# ── 异步任务 ────────────────────────────────────────────


@dataclass
class SearchJob:
    """一次检索任务的全部状态。

    `hits` 已经是**该 tab 范围内**合并后的命中（按目录并行检索的产物），
    不再是全语料原始命中——因为现在每个 tab 各自检索自己的目录集合。
    """

    job_id: str
    query: str
    status: JobStatus = "queued"
    stage: str = ""
    elapsed_s: float = 0.0
    error: str | None = None
    result: SearchResult | None = None
    hits: list[SearchHit] = field(default_factory=list)
    scope: str = "laws"
    created_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def finish(
        self,
        status: JobStatus,
        *,
        elapsed_s: float,
        stage: str = "",
        error: str | None = None,
        result: SearchResult | None = None,
    ) -> None:
        """写入终态。"""
        self.status = status
        self.stage = stage
        self.elapsed_s = elapsed_s
        self.error = error
        if result is not None:
            self.result = result
            self.hits = result.hits
        self.updated_at = time.time()

    def view(self) -> dict[str, Any]:
        """给 API 的视图。

        一个 job 只服务一个 scope（各 tab 检索各自的目录集合），因此 `hits`
        就是本 tab 的结果，不需要再按 scope 过滤。
        """
        return {
            "job_id": self.job_id,
            "query": self.query,
            "status": self.status,
            "stage": self.stage,
            "elapsed_s": round(self.elapsed_s, 1),
            "error": self.error,
            "scope": self.scope,
            "scope_label": SCOPES_BY_KEY[self.scope].label,
            "hits": [
                {
                    "path": h.path,
                    "line": h.line,
                    "text": h.text,
                    "group": h.group,
                    "title": h.title,
                    "provision": h.provision,
                }
                for h in self.hits
            ],
            "corpus_total_lines": self.result.total if self.result else None,
            "corpus_total_exact": self.result.total_exact if self.result else True,
            "corpus_provision_count": self.result.provision_count if self.result else None,
            # 被截断 / 失败的目录：UI 必须如实提示，不能假装结果完整
            "truncated_dirs": self.result.truncated_dirs if self.result else [],
            "failed_dirs": self.result.failed_dirs if self.result else [],
            # 每目录命中总数，用于在分组上标注「还有 N 行未显示」
            "dir_totals": self.result.dir_totals if self.result else {},
        }


class SearchJobManager:
    """进程内任务表。

    单 worker 部署下够用；多 worker 时要换成共享存储（与核心 scheduled_tasks 同思路）。
    这里不提前抽象——本域目前没有 Redis 依赖，也不该为一个只读检索引入。
    """

    def __init__(self) -> None:
        self._jobs: dict[str, SearchJob] = {}
        self._tasks: dict[str, asyncio.Task[None]] = {}

    # ── 生命周期 ──
    def _gc(self) -> None:
        now = time.time()
        for jid, job in list(self._jobs.items()):
            if now - job.created_at > JOB_TTL_S and job.status in ("succeeded", "failed"):
                self._jobs.pop(jid, None)
                self._tasks.pop(jid, None)

    # ── 建任务 ──
    def submit(self, query: str, *, scope: str = "laws") -> SearchJob:
        self._gc()
        job = SearchJob(job_id=uuid.uuid4().hex, query=query, scope=scope)
        self._jobs[job.job_id] = job
        self._tasks[job.job_id] = asyncio.create_task(self._run(job))
        return job

    async def _run(self, job: SearchJob) -> None:
        started = time.time()
        job.status = "running"
        job.stage = "正在按语料目录并行检索…"
        job.updated_at = time.time()
        try:
            result = await search_scope(job.query, job.scope)
            job.finish("succeeded", result=result, elapsed_s=time.time() - started)
            logger.info(
                "kb search ok job=%s scope=%s q=%r hits=%d %.1fs",
                job.job_id,
                job.scope,
                job.query,
                len(result.hits),
                time.time() - started,
            )
        except KbUnavailableError as exc:
            job.finish("failed", error=str(exc), elapsed_s=time.time() - started)
            logger.warning("kb search unavailable: %s", exc)
        except TimeoutError as exc:
            job.finish("failed", error=str(exc), elapsed_s=time.time() - started)
        except Exception as exc:  # noqa: BLE001
            job.finish("failed", error=f"检索失败：{exc}", elapsed_s=time.time() - started)
            logger.exception("kb search failed job=%s", job.job_id)

    # ── 查询 ──
    def get(self, job_id: str) -> SearchJob | None:
        return self._jobs.get(job_id)


# 模块级单例：域内只有一个知识库，无需注入容器。
# （与核心 set_web_deps 的模块级 globals 同一取舍，单进程部署下成立）
job_manager = SearchJobManager()
