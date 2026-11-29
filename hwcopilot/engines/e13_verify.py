"""E13 검증·출처 계층 — 검증 관문 (최소 버전).

모든 패치는 Gate.submit() 을 통과해야 그래프에 반영된다 (원칙 2: AI는 제안하고 코드가 승인한다).

지금 구현된 검사 (E0~E2 가 돌아가는 데 필요한 최소한):
  G-001 기준 버전 충돌      G-002 노드 종류/필수 필드
  G-003 소유권              G-004 잠긴 값(locked) 보호
  G-005 연결 종류/끝점      G-006 출처 없는 사양 숫자 -> "추정"(ai_estimate)
  G-007 규칙 검사기 (등록된 규칙의 error 가 새로 생기면 거부)
  G-008 계산 재검증 (등록된 계산기로 다시 계산해 값이 다르면 거부)

TODO(E13 담당): TASKS.md 의 E13 항목 참고. 규칙·계산기는 다른 엔진이 register_rule /
register_calc 로 꽂는다. 관문 코드 자체는 엔진별 규칙을 몰라야 한다.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Any, Callable

from ..graph.schema import (EDGE_KINDS, NODE_TYPES, SOURCED_NUMERIC_KEYS, STATUSES,
                            VERIFIED_LEVELS, can_write, required_of)
from ..graph.store import Patch, ProjectGraph

# 규칙: graph -> [Issue dict]  (Issue dict: rule_id, severity, targets, message, fixes?)
Rule = Callable[[ProjectGraph], list[dict[str, Any]]]
_RULES: dict[str, Rule] = {}
# 계산기: inputs(dict) -> 숫자 또는 {"value": 숫자, ...}
_CALCS: dict[str, Callable[..., Any]] = {}


def register_rule(name: str, fn: Rule) -> None:
    _RULES[name] = fn


def register_calc(name: str, fn: Callable[..., Any]) -> None:
    _CALCS[name] = fn


def run_rules(graph: ProjectGraph) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for name, fn in sorted(_RULES.items()):
        for issue in fn(graph):
            issue.setdefault("source_rule", name)
            out.append(issue)
    return out


@dataclass
class GateResult:
    ok: bool
    issues: list[dict[str, Any]] = field(default_factory=list)
    rev: int | None = None
    idmap: dict[str, str] = field(default_factory=dict)

    def errors_text(self) -> str:
        return "\n".join(f"[{i['rule_id']}] {i['message']}" for i in self.issues if i["severity"] == "error")


def _issue(rule_id: str, message: str, targets: list[str] | None = None, severity: str = "error") -> dict[str, Any]:
    return {"rule_id": rule_id, "severity": severity, "targets": targets or [], "message": message}


def _value_of(x: Any) -> Any:
    return x.get("value") if isinstance(x, dict) else x


class Gate:
    def __init__(self, graph: ProjectGraph) -> None:
        self.graph = graph

    # ----- 검사 -----
    def check(self, patch: Patch) -> list[dict[str, Any]]:
        g = self.graph
        issues: list[dict[str, Any]] = []
        temp_types: dict[str, str] = {}

        for op in patch.ops:
            kind = op.get("op")
            if kind == "add_node":
                node = op.get("node", {})
                t = node.get("type")
                if t not in NODE_TYPES:
                    issues.append(_issue("G-002", f"알 수 없는 노드 종류: {t}"))
                    continue
                missing = [f for f in required_of(t) if f not in node]
                if missing:
                    issues.append(_issue("G-002", f"{t} 필수 필드 누락: {missing}", [node.get("id", "?")]))
                if not can_write(patch.actor, t):
                    issues.append(_issue("G-003", f"{patch.actor} 는 {t} 의 소유 엔진이 아님", [node.get("id", "?")]))
                if node.get("status") and node["status"] not in STATUSES:
                    issues.append(_issue("G-002", f"잘못된 status: {node['status']}"))
                if node.get("verified") and node["verified"] not in VERIFIED_LEVELS:
                    issues.append(_issue("G-002", f"잘못된 verified: {node['verified']}"))
                nid = node.get("id")
                if nid and not nid.startswith("$") and nid in g.nodes:
                    issues.append(_issue("G-002", f"이미 있는 ID: {nid}", [nid]))
                if nid:
                    temp_types[nid] = t
            elif kind in ("update_fields", "remove_node"):
                nid = op.get("id", "")
                node = g.nodes.get(nid)
                if node is None:
                    if nid not in temp_types:
                        issues.append(_issue("G-002", f"없는 노드: {nid}", [nid]))
                    continue
                if not can_write(patch.actor, node["type"]):
                    issues.append(_issue("G-003", f"{patch.actor} 는 {node['type']} 의 소유 엔진이 아님", [nid]))
                if patch.actor != "user":
                    if kind == "remove_node" and node.get("status") == "locked":
                        issues.append(_issue("G-004", f"사용자가 정한 노드는 지울 수 없음: {nid}", [nid]))
                    if kind == "update_fields":
                        locked = set(node.get("locked_fields", []))
                        if node.get("status") == "locked":
                            locked |= set(op.get("fields", {}).keys())
                        hit = locked & set(op.get("fields", {}).keys())
                        if hit:
                            issues.append(_issue("G-004", f"사용자가 정한 값은 바꿀 수 없음: {nid}.{sorted(hit)} "
                                                          f"-> OpenQuestion 으로 사용자에게 물어보세요", [nid]))
                # G-001: 기준 버전 이후에 다른 패치가 이 노드를 바꿨으면 충돌
                if node.get("rev_updated", 0) > patch.base_rev:
                    issues.append(_issue("G-001", f"기준 버전 {patch.base_rev} 이후 {nid} 가 바뀜 "
                                                  f"(현재 rev {node['rev_updated']}). 뷰를 새로 받아 다시 제안하세요", [nid]))
            elif kind in ("add_edge", "remove_edge"):
                if op.get("kind") not in EDGE_KINDS:
                    issues.append(_issue("G-005", f"알 수 없는 연결 종류: {op.get('kind')}"))
                for end in (op.get("src"), op.get("dst")):
                    if end not in g.nodes and end not in temp_types:
                        issues.append(_issue("G-005", f"연결 끝점이 없음: {end}", [str(end)]))
            else:
                issues.append(_issue("G-002", f"알 수 없는 연산: {kind}"))

        # G-008 계산 재검증 (원칙 4: 계산은 코드로)
        for c in patch.calcs:
            fn = _CALCS.get(c.get("fn", ""))
            if fn is None:
                issues.append(_issue("G-008", f"등록되지 않은 계산기: {c.get('fn')}", severity="warning"))
                continue
            got = _value_of(fn(**c.get("inputs", {})))
            want = _value_of(c.get("output"))
            if isinstance(got, (int, float)) and isinstance(want, (int, float)):
                if not math.isclose(got, want, rel_tol=1e-6, abs_tol=1e-9):
                    issues.append(_issue("G-008", f"계산 불일치 {c['fn']}: 제안 {want}, 재계산 {got}"))
            elif got != want:
                issues.append(_issue("G-008", f"계산 불일치 {c['fn']}: 제안 {want}, 재계산 {got}"))
        return issues

    # ----- 출처 표시 (원칙 3) -----
    @staticmethod
    def _mark_estimates(patch: Patch) -> None:
        for op in patch.ops:
            if op["op"] != "add_node":
                continue
            node = op["node"]
            has_numbers = any(k in node for k in SOURCED_NUMERIC_KEYS) or any(
                k in itf for itf in node.get("interfaces", []) for k in SOURCED_NUMERIC_KEYS)
            if has_numbers and not (node.get("evidence") or patch.sources):
                if node.get("verified") in (None, "datasheet", "unverified"):
                    node["verified"] = "ai_estimate"
            elif patch.ai_generated and node.get("verified") in (None, "unverified"):
                node["verified"] = "ai_estimate"

    # ----- 제출 -----
    def submit(self, patch: Patch) -> GateResult:
        issues = self.check(patch)
        if any(i["severity"] == "error" for i in issues):
            return GateResult(False, issues)

        self._mark_estimates(patch)

        # G-007: 패치를 사본에 반영해 보고, 새로 생기는 error 가 있으면 거부
        if _RULES:
            before = {(i["rule_id"], tuple(sorted(i["targets"]))) for i in run_rules(self.graph)
                      if i["severity"] == "error"}
            trial = self.graph.snapshot()
            trial._apply(patch)
            new_errors = [i for i in run_rules(trial) if i["severity"] == "error"
                          and (i["rule_id"], tuple(sorted(i["targets"]))) not in before]
            if new_errors:
                return GateResult(False, issues + new_errors)

        decision_id = None
        if patch.rationale:
            decision_id = self.graph.next_id("Decision")
        idmap = self.graph._apply(patch, decision_id)
        if decision_id:
            self.graph.nodes[decision_id] = {
                "id": decision_id, "type": "Decision", "owner": patch.actor, "status": "valid",
                "verified": "rule", "rev_created": self.graph.rev, "rev_updated": self.graph.rev,
                "decision": None, "what": [op["op"] for op in patch.ops], "why": patch.rationale,
                "by": patch.actor, "calcs": patch.calcs, "evidence": patch.sources,
                "ai_generated": patch.ai_generated,
            }
        return GateResult(True, issues, self.graph.rev, idmap)
