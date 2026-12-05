# -*- coding: utf-8 -*-
"""客服接口：/cs/health、/cs/chat、/cs/chat/stream、/cs/tickets。

与 /audit 同一个范式：图之外的旁路路由。不写业务表、不进业务图。
SSE 用 `run_in_threadpool` 包同步编排，不把整个服务改成 async ——
改成 async 会波及 graph 全部节点与 RagService，收益只是几行生成器。
"""

from __future__ import annotations

import json
import uuid

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from app.cs.dao import dao_scope
from app.cs.identity import get_viewer
from app.models.scope import Viewer

router = APIRouter(prefix="/cs", tags=["客服"])


class ChatRequest(BaseModel):
    session_id: str | None = Field(default=None, description="不传则新建会话")
    message: str = Field(description="用户原话")
    confirm: bool = Field(default=False, description="用户是否已明确确认上一步动作")


def _service(request: Request):
    svc = getattr(request.app.state, "cs_service", None)
    if svc is None:
        raise HTTPException(status_code=503, detail="客服子系统未启用")
    return svc


def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"


@router.get("/health")
def health(request: Request, viewer: Viewer = Depends(get_viewer)):
    """返回装配状态与当前身份。身份不带 X-User-Id 时为匿名，查不到任何单据。"""
    return _service(request).health(viewer)


@router.post("/chat")
def chat(req: ChatRequest, request: Request, viewer: Viewer = Depends(get_viewer)):
    """一次性返回整段答案。前端浮窗用流式，这里给脚本与联调用。"""
    svc = _service(request)
    sid = req.session_id or uuid.uuid4().hex
    result = svc.handle(sid, req.message, viewer)
    result["session_id"] = sid
    return result


@router.post("/chat/stream")
async def chat_stream(req: ChatRequest, request: Request, viewer: Viewer = Depends(get_viewer)):
    """SSE：先发 start（含会话号），再发 answer（整段），最后 done。

    刻意不做逐字流：模型调用是同步的，逐字流的收益在长文本；
    客服答案通常 3 句以内，逐字流反而让"它还在想"的观感更差。
    """
    svc = _service(request)
    sid = req.session_id or uuid.uuid4().hex

    async def gen():
        yield _sse("start", {"session_id": sid})
        try:
            result = await run_in_threadpool(svc.handle, sid, req.message, viewer)
        except Exception as exc:                     # 连接已建立，只能发错误事件
            yield _sse("error", {"message": "处理失败", "detail": type(exc).__name__})
            yield _sse("done", {"session_id": sid})
            return
        yield _sse("answer", result)
        yield _sse("done", {"session_id": sid, "stage": result.get("stage", "")})

    return StreamingResponse(
        gen(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


@router.get("/tickets")
def list_tickets(request: Request, limit: int = 10, viewer: Viewer = Depends(get_viewer)):
    """坐席工作台用：列出自己名下未关闭的工单。"""
    _service(request)                                # 校验子系统已启用
    uid = viewer.user_id or viewer.employee_id
    if not uid:
        return {"tickets": [], "note": "匿名身份查不到工单"}
    with dao_scope() as dao:
        rows = dao.list_open_tickets(uid, limit=limit)
        return {"tickets": [
            {"ticket_no": t.ticket_no, "status": t.status, "category": t.category,
             "title": t.title, "case_no": t.case_no,
             "handoff": t.handoff, "created_at": t.created_at.isoformat()[:16] if t.created_at else ""}
            for t in rows
        ]}
