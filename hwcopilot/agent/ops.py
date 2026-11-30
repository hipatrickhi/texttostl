"""대화 에이전트가 제안할 수 있는 연산 — 이것만 그래프를 바꾼다 (에이전트는 상태를 직접 쓰지 못한다).

연산 (dict, "op" 키로 구분)
  set_requirement {req_id, target}             요구사항 목표값 (사용자 잠금)
  swap_part       {part_id, catalog_id}        부품을 같은 역할의 카탈로그 부품으로 (E3 가 잠긴 catalog_id 를 따른다)
  add_block       {role, name}                 기능 블록 추가 (사용자 잠금이라 E2 가 다시 계획해도 남는다)
  set_assumption  {text, asm_id?}              가정 추가, asm_id 가 있으면 그 문장을 고침
  remove_block    {block_id}                   기능 블록 빼기: 노드는 지우지 않고 excluded=True (사용자 잠금).
                                               E2 는 남겨 두되 연결하지 않고, E3 는 부품을 고르지 않고, E5 는 배선하지 않는다.

검사(check_op)를 통과한 연산만 패치가 되고, 패치는 관문(Gate)을 지나야 반영된다. 관문 결과는 연산이 바꿀 수 없다.
"""
from __future__ import annotations

import re
from typing import Any

from ..engines.e0_orchestrator import Job, Orchestrator
from ..engines.base import RunResult, Task
from ..graph.schema import owners_of
from ..graph.store import Patch
from ..services import catalog

OPS = ("set_requirement", "swap_part", "add_block", "set_assumption", "remove_block")
_ROLE_RE = re.compile(r"^[a-z][a-z0-9_]{1,40}$")


class OpError(ValueError):
    """연산이 형식·대상 검사에 걸림 (관문에 보내지 않음). 메시지는 사용자에게 그대로 보여 줘도 된다."""


def _node(g, nid: Any, node_type: str) -> dict[str, Any]:
    n = g.nodes.get(nid) if isinstance(nid, str) else None
    if n is None or n.get("type") != node_type:
        raise OpError(f"{node_type} 노드가 아님: {nid}")
    return n


def check_op(g, op: Any) -> None:
    """형식·대상 검사. 문제가 있으면 OpError."""
    if not isinstance(op, dict) or op.get("op") not in OPS:
        raise OpError(f"알 수 없는 연산: {op.get('op') if isinstance(op, dict) else op!r} (가능: {', '.join(OPS)})")
    kind = op["op"]
    if kind == "set_requirement":
        _node(g, op.get("req_id"), "Requirement")
        t = op.get("target")
        if isinstance(t, bool) or not isinstance(t, (int, float, str)) or (isinstance(t, str) and not t.strip()):
            raise OpError("target 은 숫자 또는 문장이어야 함")
    elif kind == "swap_part":
        part = _node(g, op.get("part_id"), "PartInstance")
        new = catalog.get(op.get("catalog_id") or "")
        if new is None:
            raise OpError(f"카탈로그에 없는 부품: {op.get('catalog_id')}")
        role = (g.nodes.get(part.get("block") or "") or {}).get("role")
        if role and role not in (new.get("roles") or []):
            raise OpError(f"역할이 다름: {new.get('name')} ({', '.join(new.get('roles') or [])}) 는 {role} 자리에 넣을 수 없음")
        # catalog_id 가 없는 부품(AI 제안 · 미검증)도 막지 않는다 → 카탈로그 부품으로 바꾸기
    elif kind == "add_block":
        if not _ROLE_RE.match(str(op.get("role") or "")):
            raise OpError("role 은 영문 소문자 snake_case 여야 함")
        if not str(op.get("name") or "").strip():
            raise OpError("name 이 비어 있음")
    elif kind == "remove_block":
        b = _node(g, op.get("block_id"), "FunctionBlock")
        if b.get("excluded"):
            raise OpError(f"이미 뺀 블록: {b.get('name') or b['id']}")
    elif kind == "set_assumption":
        if not str(op.get("text") or "").strip():
            raise OpError("text 가 비어 있음")
        if op.get("asm_id") is not None:
            _node(g, op["asm_id"], "Assumption")


def to_patch(g, op: dict[str, Any], rationale: str) -> tuple[Patch, str]:
    """연산 하나 → 사용자 패치와, 다시 확인할 노드 종류."""
    check_op(g, op)
    p = Patch(actor="user", base_rev=g.rev, rationale=rationale)
    kind = op["op"]
    if kind == "set_requirement":
        p.update(op["req_id"], target=op["target"])
        return p, "Requirement"
    if kind == "swap_part":
        p.update(op["part_id"], catalog_id=op["catalog_id"])
        return p, "PartInstance"
    if kind == "add_block":
        p.add_node({"id": "$b", "type": "FunctionBlock", "role": op["role"], "name": str(op["name"]).strip()[:80],
                    "spec": {}, "origin": "user_chat", "verified": "unverified"})
        return p, "FunctionBlock"
    if kind == "remove_block":
        p.update(op["block_id"], excluded=True)
        return p, "FunctionBlock"
    if op.get("asm_id"):
        p.update(op["asm_id"], text=str(op["text"]).strip()[:300])
    else:
        p.add_node({"id": "$a", "type": "Assumption", "key": "user_chat", "text": str(op["text"]).strip()[:300],
                    "verified": "unverified"})
    return p, "Assumption"


def describe(op: dict[str, Any]) -> str:
    """기록·화면용 한 줄 (연산 이름 + 핵심 인자)."""
    keys = {"set_requirement": ("req_id", "target"), "swap_part": ("part_id", "catalog_id"),
            "add_block": ("role", "name"), "set_assumption": ("asm_id", "text"),
            "remove_block": ("block_id",)}.get(op.get("op"), ())
    return f"{op.get('op')}(" + ", ".join(f"{k}={op[k]}" for k in keys if op.get(k) is not None) + ")"


def run_ops(o: Orchestrator, ops: list[dict[str, Any]], rationale: str) -> list[RunResult]:
    """연산들을 차례로 관문에 내고, 바뀐 노드의 소유 엔진과 영향받는 뒤 단계만 다시 돌린다 (Orchestrator.change 와 같은 흐름).
    관문이 하나라도 거부하면 OpError (그때까지 반영된 것은 호출한 쪽이 사본을 버리거나 복원으로 되돌린다)."""
    g = o.graph
    for i, op in enumerate(ops):
        p, node_type = to_patch(g, op, rationale if i == 0 else f"{rationale} ({describe(op)})")
        res = o.gate.submit(p)
        if not res.ok:
            raise OpError(f"{describe(op)} 를 관문이 거부: {res.errors_text()}")
        for owner in owners_of(node_type):
            if owner in o.registry and owner != "E1":
                o.queue.append(Job(owner, Task("recheck"), f"대화 {describe(op)}"))
    o.enqueue_stale("대화 변경")
    return o.run()
