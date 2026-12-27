"""程序版本与语义化比较。

独立成模块是为了让数据热更的 ``min_app_version`` 校验不依赖 PySide6。
"""

from __future__ import annotations

import re

APP_VERSION = "0.19.10"

_VERSION_RE = re.compile(r"^(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:[-+].*)?$")


def version_tuple(value: str) -> tuple[int, int, int]:
    """把 ``1.2.3`` 解析成 ``(1,2,3)``；无法解析的按 0 处理。"""
    match = _VERSION_RE.match((value or "").strip())
    if not match:
        return (0, 0, 0)
    return tuple(int(part or 0) for part in match.groups())  # type: ignore[return-value]


def version_at_least(current: str, required: str) -> bool:
    """current >= required。"""
    return version_tuple(current) >= version_tuple(required)


__all__ = ["APP_VERSION", "version_at_least", "version_tuple"]

