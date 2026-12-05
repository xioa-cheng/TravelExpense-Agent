# -*- coding: utf-8 -*-
"""工具包：import 即注册。四个域各一组，共 6 个工具。

为什么要在这里集中 import：注册靠装饰器副作用。如果没人 import，
registry 是空的，模型拿不到任何工具——而且这个错误在运行时会表现为
"模型什么都不调"，很难定位。集中 import 保证启动即完整注册。
"""

from app.cs.tools import policy, progress, service, triage  # noqa: F401
from app.cs.tools.registry import (  # noqa: F401
    all_specs, call, get, names, schemas, schemas_for,
)

__all__ = ["all_specs", "call", "get", "names", "schemas", "schemas_for"]
