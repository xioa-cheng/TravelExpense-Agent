# -*- coding: utf-8 -*-
"""客服 Agent 子系统（cs = customer service）。

与 audit/ 同构的第三条旁路：不写业务表、不进业务图。
依赖方向：api → service → domains/tools → harness → store；只读业务数据一律走 db.readonly。
"""
