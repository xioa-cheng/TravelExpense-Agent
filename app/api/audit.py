# -*- coding: utf-8 -*-
"""审计报告下载：报告是快照，生成后内容不再变。

不给列表、不给删除接口：报告是审计产出，只应被查看和归档，不应被对话系统改写。
"""

from __future__ import annotations

from fastapi import APIRouter, HTTPException
from fastapi.responses import FileResponse

from app.audit import service as audit_service

router = APIRouter(prefix="/audit", tags=["audit"])


@router.get("/reports/{report_id}.html")
def get_report(report_id: str) -> FileResponse:
    path = audit_service.read_report(report_id)
    if path is None:
        raise HTTPException(status_code=404, detail="报告不存在")
    return FileResponse(path, media_type="text/html")
