# -*- coding: utf-8 -*-
"""依赖注入：提供 Service 实例给路由，不写业务。

用延迟导入避免 main ↔ deps 循环依赖：路由注册时只拿函数引用，
真正调用时才从 main 读取已装配好的 Service 实例。
"""

from __future__ import annotations

from app.services.case_service import CaseService
from app.services.decision_service import DecisionService


def get_case_service() -> CaseService:
    from app.main import case_service
    return case_service


def get_decision_service() -> DecisionService:
    from app.main import decision_service
    return decision_service


def get_check_service():
    from app.main import check_service
    return check_service
