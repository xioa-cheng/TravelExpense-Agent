# -*- coding: utf-8 -*-
"""审计子系统：图之外的只读旁路。

四个文件，职责单一：
    loader.py   只读取数（mode=ro）
    checks.py   8 个纯函数规则，可单测、可复算
    render.py   findings → HTML，只排版不判断
    service.py  串起来，落盘，返回摘要

对外只暴露 service.build_audit_report / service.read_report。
"""
