# -*- coding: utf-8 -*-
"""人工决定路由：提交决定恢复图的 interrupt。只收参数、调 Service、返回。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import get_decision_service
from app.models.case import CaseResponse
from app.models.decision import DecisionRequest
from app.services.decision_service import DecisionService

router = APIRouter(prefix="/cases", tags=["decisions"])


@router.post("/{case_id}/decisions", response_model=CaseResponse)
def submit_decision(
    case_id: str,
    req: DecisionRequest,
    svc: DecisionService = Depends(get_decision_service),
):
    """提交人工决定，恢复图的 interrupt：返回下一个 pending 或结果。"""
    try:
        return svc.submit(case_id, req)
    except RuntimeError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
