"""AI 결과를 버리거나 덮어쓸 때 그 사실을 graph.ai_log 에 남긴다.

ai_log 약속: "kind" 칸이 없는 항목 = 실제 API 호출 1회.
다른 기록(discarded, overridden, tool_turn, cached …)은 kind 를 붙인다. 호출 수는 calls() 로 센다.
"""
from __future__ import annotations

import json
import time
from typing import Any

ITEM_MAX = 200


def _summary(item: Any) -> str:
    if isinstance(item, str):
        s = item
    else:
        try:
            s = json.dumps(item, ensure_ascii=False, default=str)
        except (TypeError, ValueError):
            s = str(item)
    return s if len(s) <= ITEM_MAX else s[:ITEM_MAX - 1] + "…"


def record_discard(log: list[dict[str, Any]] | None, engine: str, item: Any, reason: str,
                   kind: str = "discarded") -> dict[str, Any]:
    """버린(또는 덮어쓴) AI 결과 하나를 log 에 남기고 그 항목을 돌려준다. log 가 None 이면 남기지 않는다."""
    entry = {"engine": engine, "kind": kind, "item": _summary(item), "reason": reason,
             "time": time.strftime("%Y-%m-%dT%H:%M:%S")}
    if log is not None:
        log.append(entry)
    return entry


def is_call(entry: dict[str, Any]) -> bool:
    """실제 API 호출 기록인가 (kind 칸이 없으면 호출)."""
    return "kind" not in entry


def calls(log: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """ai_log 중 실제 API 호출 기록만."""
    return [e for e in (log or []) if is_call(e)]
