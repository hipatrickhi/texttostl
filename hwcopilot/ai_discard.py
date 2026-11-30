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


# 그래프에 AI 출처로 저장된 항목 (노드 type -> AI origin 값). 다른 브랜치의 origin 이름도 미리 넣어 둔다.
AI_ORIGINS: dict[str, tuple[str, ...]] = {
    "Requirement": ("ai_extracted", "ai_inferred"),
    "FunctionBlock": ("ai_suggested", "designer"),
    "PartInstance": ("ai_proposed",),
}


def proposal_counts(graph: Any) -> dict[str, int]:
    """AI 제안 개수: n(낸 항목) = used(그래프에 AI 출처로 저장) + held(버림 + AI 패치 반려).
    overridden(규칙·사용자 값에 밀림)은 사용·보류 어느 쪽에도 넣지 않고 따로 센다."""
    used = sum(1 for n in graph.nodes.values() if n.get("origin") in AI_ORIGINS.get(n.get("type"), ()))
    log = graph.ai_log or []
    held = (sum(1 for e in log if e.get("kind") == "discarded")
            + sum(1 for r in graph.rejections or [] if r.get("ai_generated")))
    overridden = sum(1 for e in log if e.get("kind") == "overridden")
    return {"n": used + held, "used": used, "held": held, "overridden": overridden}


def proposal_text(c: dict[str, int]) -> str:
    """화면 요약 문구. AI 제안이 없으면 빈 문자열."""
    if not c["n"] and not c["overridden"]:
        return ""
    s = f"AI 제안 {c['n']}개 중 {c['used']}개 사용, {c['held']}개 보류"
    return s + (f" (규칙·사용자 값 우선 {c['overridden']}개)" if c["overridden"] else "")
