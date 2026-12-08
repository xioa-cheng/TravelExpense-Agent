# -*- coding: utf-8 -*-
"""报销单路由：建单 + 查单 + 列表 + 待办 + 时间线 + 判定证据。

只收参数、调 Service、返回，不碰 DB/图。

查单失败统一返回 404：不区分"单据不存在"和"无权查看"。
区分了就等于给了一个探单接口——试出哪个号存在，再谈别的。

**路由顺序有讲究**：`/todos` 必须声明在 `/{case_id}` 之前。FastAPI 按声明顺序
匹配，`/{case_id}` 在前会把 "todos" 当成单号吃掉，`GET /cases/todos` 直接变成
"单据 todos 不存在"的 404。这类问题在本地不出、上线才出，所以顺序写死在文件里。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query

from app.api.deps import get_actor, get_case_service
from app.models.case import (
    CaseListResponse,
    CaseResponse,
    EventItem,
    SubmitRequest,
    TodoResponse,
    TracesResponse,
)
from app.models.scope import Viewer, scope_for
from app.services.case_service import CaseService

router = APIRouter(prefix="/cases", tags=["cases"])


async def _require_visible(case_id: str, actor: Viewer, svc: CaseService) -> CaseResponse:
    """数据范围校验的唯一入口：不通过一律 404，不透露单据是否真的存在。"""
    resp = await svc.get(case_id)
    if resp is None or not scope_for(actor).allows(resp):
        raise HTTPException(status_code=404, detail=f"单据 {case_id} 不存在")
    return resp


@router.post("", response_model=CaseResponse)
async def submit_case(
    req: SubmitRequest,
    actor: Viewer = Depends(get_actor),
    svc: CaseService = Depends(get_case_service),
):
    """建单并提交：返回第一个人工卡点（pending）或结果。"""
    return await svc.submit(req, actor)


@router.get("", response_model=CaseListResponse)
async def list_cases(
    status: str | None = Query(default=None, description="按状态筛选，空则全部"),
    limit: int = Query(default=50, ge=1, le=200),
    actor: Viewer = Depends(get_actor),
    svc: CaseService = Depends(get_case_service),
):
    """我的单据列表。范围完全由请求头决定，不接受前端传 employee_id。"""
    return await svc.list_cases(actor, status=status, limit=limit)


@router.get("/todos", response_model=TodoResponse)
async def list_todos(
    limit: int = Query(default=20, ge=1, le=50),
    actor: Viewer = Depends(get_actor),
    svc: CaseService = Depends(get_case_service),
):
    """待办箱：只返回"确实有一个问题在等我答"的单据。

    `total_returned` 可能小于 `current_pending_role` 命中的数量——角色列没清干净
    的历史单会被过滤掉（图里已经没有 interrupt 了）。
    """
    return await svc.todos(actor, limit=limit)


@router.get("/{case_id}", response_model=CaseResponse)
async def get_case(
    case_id: str,
    actor: Viewer = Depends(get_actor),
    svc: CaseService = Depends(get_case_service),
):
    """查单。

    pending 需要回图里读（它不落业务表），只有确实停在卡点上时才去读，
    跑完的单不会为此多付一次 checkpoint 查询。
    """
    resp = await _require_visible(case_id, actor, svc)
    if resp.current_pending_role:
        resp.pending = await svc.pending_of(case_id)
    return resp


@router.get("/{case_id}/events", response_model=list[EventItem])
async def get_events(
    case_id: str,
    actor: Viewer = Depends(get_actor),
    svc: CaseService = Depends(get_case_service),
):
    """审批时间线（append-only 事件流）。"""
    await _require_visible(case_id, actor, svc)
    return await svc.events(case_id)


@router.get("/{case_id}/traces", response_model=TracesResponse)
async def get_traces(
    case_id: str,
    actor: Viewer = Depends(get_actor),
    svc: CaseService = Depends(get_case_service),
):
    """N3/N5 的 ReAct 工具轨迹 + RAG 命中条款。

    这是"AI 凭什么这么判"的原始素材：工具轮次证明它查了、条款预览证明它引用了。
    """
    await _require_visible(case_id, actor, svc)
    return await svc.traces(case_id)
