# -*- coding: utf-8 -*-
"""报销单路由：建单 + 查单。只收参数、调 Service、返回，不碰 DB/图。

查单失败统一返回 404：不区分"单据不存在"和"无权查看"。
区分了就等于给了一个探单接口——试出哪个号存在，再谈别的。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import get_actor, get_case_service
from app.models.case import CaseResponse, SubmitRequest
from app.models.scope import Viewer, scope_for
from app.services.case_service import CaseService

router = APIRouter(prefix="/cases", tags=["cases"])


@router.post("", response_model=CaseResponse)
async def submit_case(
    req: SubmitRequest,
    actor: Viewer = Depends(get_actor),
    svc: CaseService = Depends(get_case_service),
):
    """建单并提交：返回第一个人工卡点（pending）或结果。"""
    return await svc.submit(req, actor)


@router.get("/{case_id}", response_model=CaseResponse)
async def get_case(
    case_id: str,
    actor: Viewer = Depends(get_actor),
    svc: CaseService = Depends(get_case_service),
):
    resp = await svc.get(case_id)
    # 数据范围判定复用客服那一套：未知角色 → 空范围 → 查不到，而不是放开
    if resp is None or not scope_for(actor).allows(resp):
        raise HTTPException(status_code=404, detail=f"单据 {case_id} 不存在")
    return resp
