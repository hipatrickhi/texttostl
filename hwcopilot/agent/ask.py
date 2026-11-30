"""대화 질문 규칙 (data/rules/ask.json).

설계 초안 전에 묻는 질문을 거른다:
  - 초안 전 질문은 최대 max_before_draft(3)개.
  - 한 번에 하나만 묻는다. 답을 받기 전에는 같은 질문을 다시 돌려준다 (새 질문을 쌓지 않는다).
  - "모르겠다" 류 답이면 그 질문의 추천값(_common.json questions[].recommend)을 쓰고 가정으로 남긴다.
  - "그냥 만들어 줘" 류면 질문 0개 (이후에도 묻지 않는다).
  - 이미 답했거나 정해진 것(decisions)은 다시 묻지 않는다.
E1 의 MAX_QUESTIONS(7) 는 그대로다. 이 모듈은 그 질문들 중 대화에서 실제로 물을 것만 고른다.

상태(state)는 호출한 쪽이 저장한다: {"asked": [키…], "pending": 키|None, "answers": {키: 값},
"assumptions": [문장…], "just_build": bool}.
"""
from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from ..services import domain

RULES_PATH = Path(__file__).resolve().parents[1] / "data" / "rules" / "ask.json"


@lru_cache(maxsize=1)
def rules() -> dict[str, Any]:
    return json.loads(RULES_PATH.read_text(encoding="utf-8"))


def new_state() -> dict[str, Any]:
    return {"asked": [], "pending": None, "answers": {}, "assumptions": [], "just_build": False}


def _questions() -> dict[str, dict[str, Any]]:
    return {q["key"]: q for q in domain.common()["questions"]}


def _matches(text: str, patterns: list[str]) -> bool:
    t = (text or "").strip().lower()
    return any(p in t for p in patterns)


def is_dont_know(text: str) -> bool:
    return _matches(text, rules()["dont_know_patterns"])


def is_just_build(text: str) -> bool:
    return _matches(text, rules()["just_build_patterns"])


def next_question(state: dict[str, Any], decisions: dict[str, Any] | None = None,
                  candidates: list[str] | None = None, message: str = "") -> dict[str, Any] | None:
    """다음에 물을 질문 하나 (없으면 None). candidates 는 물을 수 있는 키 (보통 E1 의 열린 질문), 없으면 공통 질문 전부."""
    r = rules()
    if message and is_just_build(message):
        state["just_build"] = True
    if state.get("just_build"):
        state["pending"] = None
        return None
    qs = _questions()
    if state.get("pending"):                                       # 한 번에 하나: 답을 받기 전에는 그 질문
        q = qs.get(state["pending"], {"key": state["pending"], "text": state["pending"]})
        return _public(q)
    if len(state.get("asked", [])) >= r["max_before_draft"]:
        return None
    done = set(state.get("answers", {})) | set(decisions or {}) | set(state.get("asked", []))
    pool = [k for k in (candidates if candidates is not None else list(qs)) if k not in done]
    order = {k: i for i, k in enumerate(r["priority"])}
    pool.sort(key=lambda k: order.get(k, len(order)))
    if not pool:
        return None
    key = pool[0]
    state.setdefault("asked", []).append(key)
    state["pending"] = key
    return _public(qs.get(key, {"key": key, "text": key}))


def _public(q: dict[str, Any]) -> dict[str, Any]:
    out = {"key": q["key"], "text": q.get("text", q["key"])}
    if "recommend" in q:
        out["recommend"] = q["recommend"]
    return out


def answer(state: dict[str, Any], text: str) -> dict[str, Any]:
    """대기 중인 질문의 답을 받는다. 반환 {key, value, assumed, assumption?}. 대기 질문이 없으면 {key: None}."""
    key = state.get("pending")
    if not key:
        if is_just_build(text):
            state["just_build"] = True
        return {"key": None, "value": None, "assumed": False}
    state["pending"] = None
    if is_just_build(text):
        state["just_build"] = True
        return {"key": key, "value": None, "assumed": False}
    q = _questions().get(key, {})
    if is_dont_know(text) and "recommend" in q:
        value = q["recommend"]
        shown = ", ".join(map(str, value)) if isinstance(value, list) else value
        sentence = rules()["assumption_text"].format(question=q.get("text", key), value=shown)
        state.setdefault("answers", {})[key] = value
        state.setdefault("assumptions", []).append(sentence)
        return {"key": key, "value": value, "assumed": True, "assumption": sentence}
    state.setdefault("answers", {})[key] = text.strip()
    return {"key": key, "value": text.strip(), "assumed": False}
