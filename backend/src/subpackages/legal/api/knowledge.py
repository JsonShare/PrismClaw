"""法律知识库 — HTTP 接口。

只做「鉴权、参数校验、调服务、组装响应」，不含业务判断（模板 §4.1 规则 4）。

五个端点：

    GET  /api/legal/kb/scopes    语料分类定义（tab 由后端下发，避免前后端各写一份）
    GET  /api/legal/kb/health    探活：MCP 是否可达，页面据此显示提示
    POST /api/legal/kb/search    建检索任务，立刻返回 job_id（不能同步，要数十秒）
    GET  /api/legal/kb/jobs/{id} 轮询任务进度 / 取结果
    GET  /api/legal/kb/document  按 path 读原文（MCP 侧约 1.65 秒，可同步）
"""

from __future__ import annotations

import logging
from typing import Annotated, Any

import httpx
from fastapi import APIRouter, Depends, HTTPException, Query

from prismclaw.app.auth.auth import get_current_user

from ..domain.knowledge import (
    SCOPES,
    SCOPES_BY_KEY,
    build_citation,
    doc_title_of_path,
    provision_label_of_path,
)
from ..services.knowledge_service import (
    KB_ERROR_HTTP_STATUS,
    KbToolError,
    KbUnavailableError,
    job_manager,
    mcp_url,
    read_law,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/legal/kb", tags=["legal-kb"])


@router.get("/scopes")
async def list_scopes(user_id: str = Depends(get_current_user)) -> dict[str, Any]:
    """语料分类定义。前端 tab 由它驱动，避免前后端各写一份。

    `top_dirs` 一并下发：前端「收录范围」条要按分类列出目录名与数量，
    目录清单的唯一来源是领域层的 `SCOPES`，不能让前端再抄一份。
    """
    return {
        "scopes": [
            {"key": s.key, "label": s.label, "top_dirs": list(s.top_dirs)}
            for s in SCOPES
        ]
    }


@router.get("/health")
async def kb_health(user_id: str = Depends(get_current_user)) -> dict[str, Any]:
    """只探 MCP 的 /health，不触发检索（一次检索要数十秒，不能当探活用）。

    只回 `available`：页面只据此显示「服务未就绪」，不展示地址与底层异常。
    排查所需的 url / 异常留在后端日志里。
    """
    health_url = ""
    try:
        url = mcp_url()
        health_url = url.replace("/mcp", "/health") if url.endswith("/mcp") else url
        async with httpx.AsyncClient(timeout=3.0) as client:
            resp = await client.get(health_url)
        return {"available": resp.status_code == 200}
    except Exception as exc:  # noqa: BLE001 — 探活失败要返回结构化状态而非抛错
        logger.warning("kb health probe failed url=%s: %s", health_url, exc)
        return {"available": False}


@router.get("/stats")
async def kb_stats(user_id: str = Depends(get_current_user)) -> dict[str, Any]:
    """语料规模：各顶层目录的条文文件数。

    数据来自 MCP 的 `/stats`（读全文索引的目录计数缓存），**不编造**：
    索引不可用时回 `available: false`，前端只显示目录名、不显示数量。

    为什么不让前端直接连 MCP：前端只认本域的 `/api/legal/kb/*`，
    不暴露 MCP 地址与端口（与 `/health` 同一约定）。
    """
    stats_url = ""
    try:
        url = mcp_url()
        stats_url = url.replace("/mcp", "/stats") if url.endswith("/mcp") else url
        async with httpx.AsyncClient(timeout=5.0) as client:
            resp = await client.get(stats_url)
        if resp.status_code != 200:
            return {"available": False}
        data = resp.json()
        if not isinstance(data, dict):
            return {"available": False}
        return data
    except Exception as exc:  # noqa: BLE001 — 统计失败不能影响页面
        logger.warning("kb stats probe failed url=%s: %s", stats_url, exc)
        return {"available": False}


@router.post("/search")
async def start_search(
    q: Annotated[str, Query(min_length=1, max_length=200, description="检索词")],
    scope: Annotated[str, Query(description="laws | cases | legis")] = "laws",
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    """建任务并立即返回。**不等待检索完成**。

    每个 tab 检索自己的目录集合（并行），所以 scope 建任务时就要定下来；
    切 tab 需要重新检索（但单 tab 只要 0.2–17 秒，不是全量的 69 秒）。
    """
    if scope not in SCOPES_BY_KEY:
        raise HTTPException(status_code=400, detail=f"未知语料分类：{scope}")
    # Query(min_length=1) 拦不住全空白：`q="   "` 长度是 3，但 strip 后为空，
    # 会对 MCP 发起一次空串全文检索（实测跑满数秒、返回 0 行）。这里显式拒绝。
    keyword = q.strip()
    if not keyword:
        raise HTTPException(status_code=400, detail="检索词不能为空")
    job = job_manager.submit(keyword, scope=scope)
    return {
        "job_id": job.job_id,
        "status": job.status,
        "poll_interval_ms": 1500,
    }


@router.get("/jobs/{job_id}")
async def get_job(
    job_id: str,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    """轮询任务。job 自带 scope，不需要调用方再传。"""
    job = job_manager.get(job_id)
    if job is None:
        raise HTTPException(status_code=404, detail="任务不存在或已过期")
    return job.view()


@router.get("/document")
async def get_document(
    path: Annotated[str, Query(min_length=1, description="MCP 返回的原始 path")],
    offset: Annotated[
        int, Query(ge=0, description="续读起点（MCP text_part.next_offset）")
    ] = 0,
    user_id: str = Depends(get_current_user),
) -> dict[str, Any]:
    """读原文。整篇体直接返回全文；条文体返回该条。

    长文档分片返回：MCP 对超过约 4 万字符的文件只给前一段，
    并回 `text_part.next_offset`（实测案例全文 57,589 字符，首段 39,963）。
    前端拿这个值作为 `offset` 再来一次，就是续读。

    ## 为什么这里要「规范化字段」而不是原样透传

    MCP 的 `read_law` 返回里 `cite` / `last_change` 等字段类型不稳定：
    `cite` 实测是**对象**（含 pincite / official_url / shows / law_url /
    archived_copies），而整篇体返回的可能是 null 或字符串。原样透传会让前端
    把对象直接塞进 JSX，触发 `Objects are not valid as a React child`
    并整页崩溃（已实测复现）。

    所以这里统一成前端可直接渲染的标量。
    """
    try:
        payload = await read_law(path, offset=offset)
    except KbUnavailableError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    except TimeoutError as exc:
        raise HTTPException(status_code=504, detail=str(exc)) from exc
    except KbToolError as exc:
        status_code = KB_ERROR_HTTP_STATUS.get(exc.status, 502)
        raise HTTPException(
            status_code=status_code,
            detail={
                "code": exc.status,
                "message": str(exc),
                "candidates": exc.candidates,
                "resolution": exc.resolution,
            },
        ) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=502, detail=str(exc)) from exc

    cite = payload.get("cite")
    cite_text = ""
    official_url = ""
    if isinstance(cite, dict):
        cite_text = str(cite.get("pincite") or "")
        official_url = str(cite.get("official_url") or cite.get("law_url") or "")
    elif isinstance(cite, str):
        cite_text = cite

    last_change = payload.get("last_change")
    # 拆成两个独立字段。原来拼成 `2015-02-28 最高人民法院` 一行，读起来像
    # 「2015-02-28 发布自最高法」，实际是两个不同含义：版本生效日、来源版本。
    version_date = ""
    version_law = ""
    if isinstance(last_change, dict):
        version_date = str(last_change.get("in_force") or last_change.get("enacted") or "")
        version_law = str(last_change.get("law") or "")
    elif isinstance(last_change, str):
        version_date = last_change

    # MCP 的 `in_force` 是**布尔值**，实测语义是「该文件在查询日期（默认今天）
    # 是否存在生效版本」，**不是**「这部法律现在是否仍然有效」。两者不能混。
    #
    # 实测反证：
    #   劳动合同法 第022条  date=1990-01-01 → in_force=False
    #       正文说 "was not yet in force on 1990-01-01"（那时还没生效）
    #   同一文件 date=2030-01-01 → in_force=True
    #   《合同法》（2021-01-01 已被民法典取代）→ in_force=True
    #
    # 所以 False 只说明「这个时点没有生效版本」，可能是尚未生效，也可能是
    # 数据记录到此刻为止没有该条——不能直接说成「已失效」。
    # 而 `last_change.in_force` 是该**版本**的生效日，任何情况下都不是作废日。
    raw_in_force = payload.get("in_force")
    in_force_flag: bool | None = raw_in_force if isinstance(raw_in_force, bool) else None

    # 标题 / 条号 / 引用全部由领域层算，前端不再自己 split path。
    # 早先前端重复实现了一遍 path 推导，且没处理 `全文.md` 兜底
    # （国务院公报里大量文件叫「全文」，会显示成一整屏「全文」）。
    real_path = str(payload.get("path") or path)
    title = doc_title_of_path(real_path)
    provision = provision_label_of_path(real_path)
    as_of = str(payload.get("date") or "")
    citation = build_citation(
        cite_text, title=title, provision=provision, as_of=as_of
    )

    return {
        "path": real_path,
        "title": title,
        "provision": provision,
        "text": payload.get("text") or "",
        "text_part": payload.get("text_part"),
        # 该时点无生效版本时 MCP 返回 text=None，`why` 是它给出的原因原文
        # （「was not yet in force on …」「is not in this record at any date…」）。
        # 这是唯一能区分「尚未生效 / 已被移除 / 记录未覆盖」的依据，必须透传。
        "why": str(payload.get("why") or ""),
        # 规范引用（可直接抄进文书）+ 原始串（英文，仅核对用）
        "citation": {
            "text": citation.text,
            "as_of": citation.as_of,
            "raw": citation.raw,
        },
        "official_url": official_url,
        # 版本来源拆开，避免「2015-02-28 最高人民法院」这种歧义拼接
        "version_date": version_date,
        "version_law": version_law,
        "as_of": as_of,
        "in_force": in_force_flag,
        "caveats": [str(c) for c in (payload.get("caveats") or [])],
        "changes_count": payload.get("changes_count"),
    }
