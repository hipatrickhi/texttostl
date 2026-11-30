"""대화 한 턴: 사용자 메시지 → 답(answer) / 되묻기(question) / 변경 제안(proposal, 미리보기 포함) / 오류(error).

- 그래프를 바꾸지 않는다. 변경은 ops.py 의 연산으로만 제안하고, 미리보기(사본)로 결과를 보여 준다. 적용은 apply.py.
- 설명(explain)은 저장된 근거(노드의 decision → Decision.why·calcs, PartSpec 의 이유)만 읽어 답한다.
- AI 가 꺼져 있거나 실패하면 규칙: "왜 …?" → 설명, "더 센/싼 …(으)로" → PartSpec 후보 등급(tier) 이동으로 swap_part,
  "<요구> 를 <숫자> 로" → set_requirement. AI 가 켜져 있으면 LLM.json 한 번 (연산은 ops.OPS 만 허용).
- E0 handle() 은 부르지 않는다 (handle 은 메시지를 OpenQuestion 으로 기록해 rev 를 바꾼다).
"""
from __future__ import annotations

import json
import re
from typing import Any

from ..engines.e0_orchestrator import classify_intent
from ..graph.store import ProjectGraph
from ..graph.views import build_view
from .ops import OPS, OpError, check_op, describe
from .preview import preview

# 문장 속 낱말 → 블록 역할 (앞에 있을수록 먼저 맞춘다)
ROLE_WORDS: list[tuple[str, str]] = [
    ("드라이버", "motor_driver"), ("driver", "motor_driver"),
    ("레귤레이터", "power_regulation"), ("강압", "power_regulation"), ("regulator", "power_regulation"),
    ("퓨즈", "power_protection"), ("스위치", "power_protection"),
    ("배터리", "power_source"), ("전지", "power_source"), ("전원", "power_source"), ("battery", "power_source"),
    ("모터", "drive_motor"), ("motor", "drive_motor"),
    ("보드", "controller"), ("제어", "controller"), ("마이컴", "controller"), ("controller", "controller"),
    ("센서", "sensor_"), ("sensor", "sensor_"),
    ("섀시", "chassis"), ("차체", "chassis"), ("chassis", "chassis"),
]
UP_WORDS = ("센", "강한", "세게", "큰", "빠른", "힘센", "좋은", "고급", "성능", "높은", "오래")
DOWN_WORDS = ("싼", "저렴", "작은", "가벼운", "약한", "낮은", "싸게", "저가")
METRIC_WORDS = {"속도": "speed", "무게": "mass", "질량": "mass", "사용 시간": "runtime", "작동 시간": "runtime",
                "시간": "runtime", "경사": "incline", "기울기": "incline"}

SYSTEM = ("너는 학생 하드웨어 설계 도우미다. 주어진 설계 요약·근거·최근 대화만 보고 답한다. 숫자·부품을 지어내지 않는다. "
          "설계를 바꾸자는 요청이면 kind=proposal 과 ops 를 낸다. ops 는 아래 연산만 쓴다:\n"
          "  set_requirement {req_id, target} / swap_part {part_id, catalog_id} / add_block {role, name} / "
          "set_assumption {text, asm_id?} / remove_block {block_id}\n"
          "ID 는 요약에 있는 것만 쓴다. 무엇을 바꿀지 모호하면 kind=question 으로 선택지 2~4개와 추천 하나를 낸다. "
          "설명 요청이면 kind=answer 로 근거를 들어 짧게 답한다.")
SCHEMA: dict[str, Any] = {
    "type": "object", "additionalProperties": False,
    "required": ["kind", "text", "options", "recommend", "ops"],
    "properties": {
        "kind": {"type": "string", "enum": ["answer", "question", "proposal"]},
        "text": {"type": "string"},
        "options": {"type": "array", "items": {"type": "string"}},
        "recommend": {"type": "string"},
        "ops": {"type": "array", "items": {
            "type": "object", "additionalProperties": False, "required": ["op"],
            "properties": {"op": {"type": "string"}, "req_id": {"type": "string"}, "target": {"type": "number"},
                           "part_id": {"type": "string"}, "catalog_id": {"type": "string"},
                           "role": {"type": "string"}, "name": {"type": "string"},
                           "text": {"type": "string"}, "asm_id": {"type": "string"},
                           "block_id": {"type": "string"}}}},
    },
}


# ---------------------------------------------------------------- 찾기·설명 (읽기만)
def _block_role(g: ProjectGraph, nid: str) -> str:
    n = g.nodes.get(nid) or {}
    return n.get("role") or (g.nodes.get(n.get("block") or "") or {}).get("role") or ""


def find_targets(g: ProjectGraph, text: str, refs: list[str] | None = None) -> list[str]:
    """누른 항목(refs) 먼저, 없으면 문장 속 낱말로 고른 부품(PartInstance) ID — 없으면 블록 ID."""
    refs = [r for r in (refs or []) if r in g.nodes]
    if refs:
        return refs
    t = text.lower()
    for word, role in ROLE_WORDS:
        if word in t:
            parts = [p["id"] for p in g.by_type("PartInstance") if _block_role(g, p["id"]).startswith(role)]
            if parts:
                return sorted(parts)
            blocks = [b["id"] for b in g.by_type("FunctionBlock") if b.get("role", "").startswith(role)]
            if blocks:
                return sorted(blocks)
    return []


def explain(g: ProjectGraph, node_id: str) -> dict[str, Any]:
    """저장된 근거만: 노드를 만든 Decision 의 이유·계산, 부품이면 PartSpec 의 고른 이유와 다른 후보."""
    n = g.nodes.get(node_id)
    if n is None:
        return {"id": node_id, "found": False}
    d = g.nodes.get(n.get("decision") or "") or {}
    out: dict[str, Any] = {"id": node_id, "found": True, "type": n["type"], "name": n.get("name") or n.get("text"),
                           "why": d.get("why"), "by": d.get("by"),
                           "calcs": [{"fn": c.get("fn"), "output": c.get("output")} for c in d.get("calcs", [])][:6]}
    if n["type"] == "PartInstance":
        spec = next((s for s in g.by_type("PartSpec") if s.get("block") == n.get("block")), {})
        chosen = next((o for o in spec.get("options", []) if o.get("catalog_id") == n.get("catalog_id")), {})
        out.update({"tier": n.get("tier") or spec.get("chosen"), "choice_why": chosen.get("why"),
                    "explanation": spec.get("explanation"), "sizing": spec.get("sizing"),
                    "derived": spec.get("derived"),
                    "alternatives": [{"tier": o.get("tier"), "name": o.get("name"), "catalog_id": o.get("catalog_id"),
                                      "price_krw": o.get("price_krw")}
                                     for o in spec.get("options", []) if o.get("catalog_id") != n.get("catalog_id")]})
    return out


def _explain_text(info: dict[str, Any]) -> str:
    if not info.get("found"):
        return "그 항목을 설계에서 찾지 못했어요."
    lines = [f"{info.get('name') or info['id']}"]
    if info.get("choice_why"):
        lines.append(f"고른 이유: {info['choice_why']}")
    if info.get("explanation"):
        lines.append(info["explanation"])
    if info.get("why"):
        lines.append(f"결정 기록: {info['why']} ({info.get('by')})")
    sizing = info.get("sizing") or {}
    for k, v in list(sizing.items())[:2]:
        lines.append(f"계산 {k}: " + ", ".join(f"{a}={b}" for a, b in (v or {}).items()))
    alts = info.get("alternatives") or []
    if alts:
        lines.append("다른 후보: " + ", ".join(f"{a['name']}({a['tier']})" for a in alts[:3]))
    return "\n".join(lines)


# ---------------------------------------------------------------- 규칙 경로
def _direction(t: str) -> int:
    if any(w in t for w in DOWN_WORDS):
        return -1
    if any(w in t for w in UP_WORDS):
        return 1
    return 0


def _tier_swap(g: ProjectGraph, part_id: str, direction: int) -> dict[str, Any] | None:
    """PartSpec 후보에서 한 등급 위(성능)·아래(저가)로. 지금 것과 같은 부품이면 없음."""
    p = g.nodes[part_id]
    spec = next((s for s in g.by_type("PartSpec") if s.get("block") == p.get("block")), {})
    want = "performance" if direction > 0 else "budget"
    opt = next((o for o in spec.get("options", []) if o.get("tier") == want), None)
    if not opt or not opt.get("catalog_id") or opt["catalog_id"] == p.get("catalog_id"):
        return None
    return {"op": "swap_part", "part_id": part_id, "catalog_id": opt["catalog_id"]}


def _requirement_op(g: ProjectGraph, text: str) -> dict[str, Any] | None:
    num = re.search(r"(-?\d+(?:\.\d+)?)", text)
    if not num:
        return None
    for word, metric in METRIC_WORDS.items():
        if word in text:
            req = next((r for r in g.by_type("Requirement") if r.get("metric") == metric), None)
            if req:
                return {"op": "set_requirement", "req_id": req["id"], "target": float(num.group(1))}
    return None


def _rule_turn(g: ProjectGraph, text: str, refs: list[str]) -> dict[str, Any]:
    intent = classify_intent(text, True)
    targets = find_targets(g, text, refs)
    if intent == "question":
        if not targets:
            return {"kind": "answer", "text": "어느 부품이나 항목에 대해 궁금한지 알려 주세요. 부품 카드의 '이것에 대해 묻기' 를 눌러도 돼요."}
        return {"kind": "answer", "text": _explain_text(explain(g, targets[0])), "refs": targets[:1]}
    if intent == "change_requirement":
        req_op = _requirement_op(g, text)
        if req_op:
            return {"kind": "proposal", "ops": [req_op]}
        direction = _direction(text)
        parts = [t for t in targets if g.nodes[t]["type"] == "PartInstance"]
        if not parts:
            names = [p.get("name") for p in sorted(g.by_type("PartInstance"), key=lambda x: x["id"])][:4]
            return {"kind": "question", "text": "어떤 부품을 바꿀까요?", "options": names,
                    "recommend": names[0] if names else None}
        if direction == 0:
            return {"kind": "question", "text": f"{g.nodes[parts[0]].get('name')} 를 어떻게 바꿀까요?",
                    "options": ["더 성능 좋은 것으로", "더 싼 것으로"], "recommend": "더 성능 좋은 것으로"}
        op = _tier_swap(g, parts[0], direction)
        if op is None:
            word = "더 성능 좋은" if direction > 0 else "더 싼"
            return {"kind": "answer",
                    "text": f"{g.nodes[parts[0]].get('name')} 보다 {word} 후보가 카탈로그 조건 안에 없어요."}
        return {"kind": "proposal", "ops": [op]}
    return {"kind": "answer", "text": "설계에 대해 묻거나(예: 왜 이 드라이버야?) 바꿀 것을 말해 주세요 (예: 모터를 더 센 것으로)."}


# ---------------------------------------------------------------- AI 경로
def _ai_turn(g: ProjectGraph, text: str, refs: list[str], history: list[dict[str, Any]], llm: Any) -> dict[str, Any] | None:
    view = build_view(g, "build", refs or None)
    parts = [{"id": p["id"], "role": _block_role(g, p["id"]), "name": p.get("name"), "catalog_id": p.get("catalog_id")}
             for p in g.by_type("PartInstance")]
    reqs = [{"id": r["id"], "metric": r.get("metric"), "target": r.get("target"), "unit": r.get("unit")}
            for r in g.by_type("Requirement")]
    context = {"parts": parts, "requirements": reqs, "explain": [explain(g, r) for r in (refs or find_targets(g, text))[:3]],
               "view_nodes": len(view.get("nodes", [])) if isinstance(view, dict) else None,
               "recent": [{"role": h.get("role"), "text": h.get("text")} for h in history[-10:] if h.get("text")]}
    prompt = f"설계 요약과 근거:\n{json.dumps(context, ensure_ascii=False, default=str)[:12000]}\n\n사용자: {text}"
    return llm.json(system=SYSTEM, prompt=prompt, schema=SCHEMA, engine="CHAT", log=g.ai_log)


def turn(g: ProjectGraph, text: str, refs: list[str] | None = None, history: list[dict[str, Any]] | None = None,
         llm: Any = None) -> dict[str, Any]:
    """한 턴. 반환 {kind, text, options?, recommend?, proposal?(미리보기 결과)}. 그래프 상태(rev·노드)는 바꾸지 않는다."""
    text = (text or "").strip()[:1000]
    refs = [r for r in (refs or []) if isinstance(r, str) and r in g.nodes][:5]
    if not text:
        return {"kind": "error", "text": "메시지가 비어 있어요."}
    out = None
    source = "rule"
    if llm is not None and llm.available():
        got = _ai_turn(g, text, refs, history or [], llm)
        if isinstance(got, dict) and got.get("kind") in ("answer", "question", "proposal"):
            out, source = got, "ai"
    if out is None:
        out = _rule_turn(g, text, refs)
    res: dict[str, Any] = {"kind": out["kind"], "text": out.get("text", ""), "source": source}
    if out["kind"] == "question":
        opts = [str(o) for o in (out.get("options") or []) if str(o).strip()][:4]
        res.update({"options": opts, "recommend": out.get("recommend") if out.get("recommend") in opts else
                    (opts[0] if opts else None)})
    if out["kind"] != "proposal":
        return res
    ops = out.get("ops") or []
    if not ops:
        return {**res, "kind": "answer", "text": res["text"] or "바꿀 내용을 정하지 못했어요. 조금 더 구체적으로 말해 주세요."}
    try:
        for op in ops:
            check_op(g, op)
    except OpError as e:
        return {"kind": "error", "source": source, "text": f"제안을 만들 수 없어요: {e}"}
    ops = [{k: v for k, v in op.items() if v not in (None, "")} for op in ops]
    rationale = f"대화: {text[:200]} / {', '.join(describe(op) for op in ops)}"
    prev = preview(g, ops, rationale)
    if not prev["ok"]:
        return {"kind": "error", "source": source, "text": f"이 변경은 검사를 통과하지 못했어요: {prev['reason']}",
                "proposal": {k: v for k, v in prev.items() if not k.startswith("_") and k != "patches"}}
    out_prop = {**res, "kind": "proposal", "text": res["text"] or _proposal_text(prev), "proposal": prev}
    if prev.get("related_blocks"):          # 블록을 빼면 같이 쓸모없어지는 블록을 선택지로 (자동으로 빼지는 않음)
        out_prop["text"] += "\n" + "\n".join(r["question"] for r in prev["related_blocks"])
        out_prop["options"] = ["이대로 적용"] + [f"{r['name']} 도 같이 빼기" for r in prev["related_blocks"]][:3]
        out_prop["recommend"] = "이대로 적용"
    return out_prop


def _proposal_text(prev: dict[str, Any]) -> str:
    lines = []
    for c in prev.get("parts_changed", []):
        b, a = (c.get("before") or {}).get("name") or "없음", (c.get("after") or {}).get("name") or "없음"
        lines.append(f"{c.get('role')}: {b} → {a}")
    d = prev.get("bom_diff_krw") or [0, 0]
    if any(d):
        lines.append(f"가격 차이: {d[0]:+,}~{d[1]:+,}원")
    if prev.get("new_safety_issues"):
        lines.append("새 안전 확인: " + "; ".join(i["message"] or i["rule_id"] for i in prev["new_safety_issues"][:3]))
    return "이렇게 바뀌어요. 적용할까요?\n" + "\n".join(lines) if lines else "바뀌는 부품은 없어요. 적용할까요?"


__all__ = ["OPS", "explain", "find_targets", "turn"]
