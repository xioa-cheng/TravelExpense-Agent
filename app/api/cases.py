# -*- coding: utf-8 -*-
"""报销单路由：建单 + 查单。只收参数、调 Service、返回，不碰 DB/图。"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException

from app.api.deps import get_case_service
from app.models.case import CaseResponse, SubmitRequest
from app.services.case_service import CaseService

router = APIRouter(prefix="/cases", tags=["cases"])


@router.post("", response_model=CaseResponse)
def submit_case(req: SubmitRequest, svc: CaseService = Depends(get_case_service)):
    """建单并提交：返回第一个人工卡点（pending）或结果。"""
    return svc.submit(req)


@router.get("/{case_id}", response_model=CaseResponse)
def get_case(case_id: str, svc: CaseService = Depends(get_case_service)):
    resp = svc.get(case_id)
    if resp is None:
        raise HTTPException(status_code=404, detail=f"单据 {case_id} 不存在")
    return resp
