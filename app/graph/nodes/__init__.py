# -*- coding: utf-8 -*-
"""父图节点：工具节点 N1/N2/N4/N6/N7/N8；
N3 拆为 N3a(compute 单Agent) + N3b(confirm 人工卡点)；
N5 拆为 N5a(compute 模型节点) + N5b(confirm 人工卡点)。

拆 compute/confirm 的原因：LangGraph resume 只重放含 interrupt 的节点。
把模型/RAG 放在无 interrupt 的 compute 节点，人工确认时不会重复调用。
"""

from __future__ import annotations

from app.graph.nodes.n1_trip import n1
from app.graph.nodes.n2_submit import n2
from app.graph.nodes.n3_precheck import n3_compute, n3_confirm
from app.graph.nodes.n4_project import n4
from app.graph.nodes.n5_finance_review import n5_compute, n5_confirm
from app.graph.nodes.n6_approval import n6
from app.graph.nodes.n7_batch import n7
from app.graph.nodes.n8_payment import n8
