# -*- coding: utf-8 -*-
"""人工决定路由：提交决定恢复图的 interrupt。只收参数、调 Service、返回。

错误映射不在这里做：领域错误统一在 main.py 的 AppError handler 里转 HTTP 状态码，
路由层保持"零业务分支"，否则每加一种拒绝理由就要在路由里多写一个 except。
"""

from __future__ import annotations

from fastapi import APIRouter, Depends

from app.api.deps import get_actor, get_decision_service
from app.models.case import CaseResponse
from app.models.decision import DecisionRequest
from app.models.scope import Viewer
from app.services.decision_service import DecisionService

router = APIRouter(prefix="/cases", tags=["decisions"])


@router.post("/{case_id}/decisions", response_model=CaseResponse)
async def submit_decision(
    case_id: str,
    req: DecisionRequest,
    actor: Viewer = Depends(get_actor),
    svc: DecisionService = Depends(get_decision_service),
):
    """提交人工决定，恢复图的 interrupt：返回下一个 pending 或结果。"""
    return await svc.submit(case_id, req, actor)
